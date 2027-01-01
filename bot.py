import asyncio
import html
import logging
import os
import random
import sqlite3
import time
import uuid
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

# ================= КОНФИГУРАЦИЯ =================
BOT_TOKEN = os.getenv("BOT_TOKEN")
OWNER_ID = int(os.getenv("OWNER_ID", 0))
DB_PATH = "bot_database.db"
ANTIFLOOD_SECONDS = 0.5
MESSAGES_PER_TICKET = 100
DAILY_BONUS_SECONDS = 86400  # 24 часа
REQUIRED_CHANNEL = "@yuiimp3_stars"
REQUIRED_CHANNEL_URL = "https://t.me/yuiimp3_stars"
# ================================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()

# Антифлуд: время последнего засчитанного сообщения от пользователя
last_message_time: dict[int, float] = {}

# Активные игры «Камень, ножницы, бумага» в чатах
rps_games: dict[str, dict] = {}


# ================= РАБОТА С БАЗОЙ ДАННЫХ =================
def init_db():
    now_ts = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT DEFAULT '',
                role TEXT DEFAULT 'user',
                tickets INTEGER DEFAULT 0,
                channel_link TEXT DEFAULT 'Не указана',
                started INTEGER DEFAULT 0,
                last_daily_ticket INTEGER DEFAULT 0
            )
        """)
        # Миграция старых баз данных для таблицы users
        cursor.execute("PRAGMA table_info(users)")
        user_cols = [row[1] for row in cursor.fetchall()]
        if "full_name" not in user_cols:
            cursor.execute("ALTER TABLE users ADD COLUMN full_name TEXT DEFAULT ''")
        if "started" not in user_cols:
            cursor.execute("ALTER TABLE users ADD COLUMN started INTEGER DEFAULT 1")
        if "last_daily_ticket" not in user_cols:
            cursor.execute(f"ALTER TABLE users ADD COLUMN last_daily_ticket INTEGER DEFAULT {now_ts}")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS wins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                role TEXT,
                choice TEXT,
                prize TEXT DEFAULT '',
                created_at TEXT
            )
        """)
        cursor.execute("PRAGMA table_info(wins)")
        win_cols = [row[1] for row in cursor.fetchall()]
        if "prize" not in win_cols:
            cursor.execute("ALTER TABLE wins ADD COLUMN prize TEXT DEFAULT ''")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                chat_id INTEGER DEFAULT 0,
                created_at INTEGER
            )
        """)
        cursor.execute("PRAGMA table_info(messages)")
        msg_cols = [row[1] for row in cursor.fetchall()]
        if "chat_id" not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN chat_id INTEGER DEFAULT 0")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS groups (
                chat_id INTEGER PRIMARY KEY
            )
        """)
        conn.commit()


def register_or_update_user(
    user_id: int,
    username: str | None,
    full_name: str = "",
    mark_started: bool = False,
):
    uname = f"@{username}" if username else "Без юзернейма"
    now_ts = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT user_id, started, last_daily_ticket FROM users WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        if row:
            started_val = 1 if (mark_started or row[1] == 1) else 0
            last_daily = row[2]
            if mark_started and last_daily == 0:
                last_daily = now_ts
            cursor.execute(
                "UPDATE users SET username = ?, full_name = ?, started = ?, last_daily_ticket = ? WHERE user_id = ?",
                (uname, full_name, started_val, last_daily, user_id),
            )
        else:
            role = "owner" if user_id == OWNER_ID else "user"
            started_val = 1 if mark_started else 0
            last_daily = now_ts if mark_started else 0
            cursor.execute(
                """
                INSERT INTO users (user_id, username, full_name, role, tickets, started, last_daily_ticket)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (user_id, uname, full_name, role, started_val, last_daily),
            )
        conn.commit()


def get_user(user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        return cursor.fetchone()


def get_started_users():
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE started = 1")
        return cursor.fetchall()


def get_all_admins():
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE role = 'admin'")
        return cursor.fetchall()


def save_group(chat_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("INSERT OR IGNORE INTO groups (chat_id) VALUES (?)", (chat_id,))
        conn.commit()


def remove_group(chat_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM groups WHERE chat_id = ?", (chat_id,))
        conn.commit()


def get_all_groups() -> list[int]:
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT chat_id FROM groups")
        return [row[0] for row in cursor.fetchall()]


def set_role(user_id: int, role: str):
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
        if cursor.fetchone():
            cursor.execute("UPDATE users SET role = ? WHERE user_id = ?", (role, user_id))
        else:
            cursor.execute(
                "INSERT INTO users (user_id, username, role, tickets, started) VALUES (?, 'Неизвестен', ?, 0, 0)",
                (user_id, role),
            )
        conn.commit()


def add_tickets(user_id: int, amount: int) -> bool:
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT tickets FROM users WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        if not row:
            return False
        new_balance = max(0, row[0] + amount)
        cursor.execute("UPDATE users SET tickets = ? WHERE user_id = ?", (new_balance, user_id))
        conn.commit()
        return True


def update_channel_link(user_id: int, link: str):
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE users SET channel_link = ? WHERE user_id = ?",
            (link, user_id),
        )
        conn.commit()


def get_role(user_id: int) -> str:
    if user_id == OWNER_ID:
        return "owner"
    user = get_user(user_id)
    return user["role"] if user else "user"


def record_win(user_id: int, username: str, role_text: str, choice_text: str, prize: str):
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO wins (user_id, username, role, choice, prize, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, username, role_text, choice_text, prize, created_at),
        )
        conn.commit()


def get_wins(user_id: int | None = None, limit: int = 20):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        if user_id is None:
            cursor.execute("SELECT * FROM wins ORDER BY id DESC LIMIT ?", (limit,))
        else:
            cursor.execute(
                "SELECT * FROM wins WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            )
        return cursor.fetchall()


def record_message(user_id: int, chat_id: int) -> int:
    """Сохраняет сообщение и возвращает общее количество сообщений пользователя."""
    now_ts = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO messages (user_id, chat_id, created_at) VALUES (?, ?, ?)",
            (user_id, chat_id, now_ts),
        )
        cursor.execute("SELECT COUNT(*) FROM messages WHERE user_id = ?", (user_id,))
        total = cursor.fetchone()[0]
        conn.commit()
        return total


def get_message_stats(user_id: int) -> tuple[int, int]:
    day_ago = int(time.time()) - DAILY_BONUS_SECONDS
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM messages WHERE user_id = ?", (user_id,))
        total = cursor.fetchone()[0]
        cursor.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id = ? AND created_at >= ?",
            (user_id, day_ago),
        )
        last_day = cursor.fetchone()[0]
        return total, last_day


def get_chat_top_stats(chat_id: int, limit: int = 15):
    day_ago = int(time.time()) - DAILY_BONUS_SECONDS
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT
                m.user_id,
                COALESCE(u.username, 'Без юзернейма') AS username,
                COALESCE(u.full_name, '') AS full_name,
                COUNT(*) AS total_msgs,
                SUM(CASE WHEN m.created_at >= ? THEN 1 ELSE 0 END) AS day_msgs
            FROM messages m
            LEFT JOIN users u ON m.user_id = u.user_id
            WHERE m.chat_id = ?
            GROUP BY m.user_id
            ORDER BY total_msgs DESC
            LIMIT ?
            """,
            (day_ago, chat_id, limit),
        )
        return cursor.fetchall()


def format_display_name(user_row) -> str:
    username = user_row["username"] if user_row["username"] else "Без юзернейма"
    full_name = user_row["full_name"] if user_row["full_name"] else ""
    if username != "Без юзернейма":
        return html.escape(username)
    if full_name:
        return html.escape(full_name)
    return f"ID {user_row['user_id']}"


# ================= ПРОВЕРКА ПОДПИСКИ =================
async def is_subscribed(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    try:
        member = await bot.get_chat_member(chat_id=REQUIRED_CHANNEL, user_id=user_id)
        return member.status in {"creator", "administrator", "member", "restricted"}
    except Exception:
        return False


def get_sub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Подписаться на канал", url=REQUIRED_CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ Проверить подписку", callback_data="check_sub")],
    ])


async def ensure_subscribed_message(message: Message) -> bool:
    if await is_subscribed(message.from_user.id):
        return True
    await message.answer(
        f"❗️ Для использования бота необходимо подписаться на канал {REQUIRED_CHANNEL}.\n"
        f"После подписки нажмите кнопку ниже:",
        reply_markup=get_sub_keyboard(),
    )
    return False


# ================= СОСТОЯНИЯ (FSM) =================
class AdminStates(StatesGroup):
    waiting_add_admin_id = State()
    waiting_remove_admin_id = State()
    waiting_broadcast_admins_text = State()
    waiting_broadcast_all_text = State()
    waiting_broadcast_chats_text = State()
    waiting_ticket_user_id = State()
    waiting_ticket_amount = State()
    waiting_channel_link = State()


# ================= КЛАВИАТУРЫ =================
def get_main_menu(role: str) -> ReplyKeyboardMarkup:
    if role == "owner":
        buttons = [
            [KeyboardButton(text="👤 Мой профиль"), KeyboardButton(text="👑 Профили админов")],
            [KeyboardButton(text="🎟 Выдать билеты"), KeyboardButton(text="🛒 Купить билеты")],
            [KeyboardButton(text="📢 Рассылка админам"), KeyboardButton(text="📣 Рассылка всем")],
            [KeyboardButton(text="💬 Написать в чаты")],
            [KeyboardButton(text="➕ Добавить админа"), KeyboardButton(text="➖ Удалить админа")],
            [KeyboardButton(text="🪙 Монетка"), KeyboardButton(text="📜 История выигрышей")],
        ]
    elif role == "admin":
        buttons = [
            [KeyboardButton(text="👤 Мой профиль"), KeyboardButton(text="🔗 Изменить канал")],
            [KeyboardButton(text="🪙 Монетка"), KeyboardButton(text="🛒 Купить билеты")],
            [KeyboardButton(text="📜 История выигрышей")],
        ]
    else:
        buttons = [
            [KeyboardButton(text="👤 Мой профиль"), KeyboardButton(text="🛒 Купить билеты")],
            [KeyboardButton(text="🪙 Монетка"), KeyboardButton(text="📜 История выигрышей")],
        ]
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def get_coin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🦅 Орёл", callback_data="coin:heads"),
            InlineKeyboardButton(text="🪙 Решка", callback_data="coin:tails"),
        ]
    ])


def get_rps_keyboard(game_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🪨 Камень", callback_data=f"rps:{game_id}:rock"),
            InlineKeyboardButton(text="✂️ Ножницы", callback_data=f"rps:{game_id}:scissors"),
            InlineKeyboardButton(text="📄 Бумага", callback_data=f"rps:{game_id}:paper"),
        ],
        [
            InlineKeyboardButton(text="❌ Отменить / Отказаться", callback_data=f"rps_cancel:{game_id}"),
        ],
    ])


# ================= ОТСЛЕЖИВАНИЕ ДОБАВЛЕНИЯ В ЧАТЫ =================
@router.my_chat_member()
async def on_bot_chat_member(event: ChatMemberUpdated):
    if event.chat.type in {"group", "supergroup"}:
        if event.new_chat_member.status in {"member", "administrator"}:
            save_group(event.chat.id)
        elif event.new_chat_member.status in {"left", "kicked"}:
            remove_group(event.chat.id)


# ================= ОБЩИЕ ХЭНДЛЕРЫ =================
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    if message.chat.type != "private":
        save_group(message.chat.id)
        bot_info = await bot.get_me()
        await message.reply(
            f"Нажмите /start в личных сообщениях бота: https://t.me/{bot_info.username}"
        )
        return

    await state.clear()
    register_or_update_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
        mark_started=True,
    )
    if not await ensure_subscribed_message(message):
        return
    role = get_role(message.from_user.id)

    role_names = {
        "owner": "Владелец",
        "admin": "Администратор",
        "user": "Пользователь",
    }
    await message.answer(
        f"Привет! Ваша роль: <b>{role_names[role]}</b>.\nВыберите действие в меню ниже:",
        parse_mode="HTML",
        reply_markup=get_main_menu(role),
    )


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(callback: CallbackQuery):
    if await is_subscribed(callback.from_user.id):
        register_or_update_user(
            callback.from_user.id,
            callback.from_user.username,
            callback.from_user.full_name,
            mark_started=True,
        )
        role = get_role(callback.from_user.id)
        await callback.message.delete()
        await callback.message.answer(
            "✅ Подписка подтверждена! Выберите действие в меню ниже:",
            reply_markup=get_main_menu(role),
        )
        await callback.answer()
    else:
        await callback.answer("❌ Вы ещё не подписаны на канал!", show_alert=True)


@router.message(F.chat.type == "private", F.text == "🛒 Купить билеты")
async def buy_tickets(message: Message):
    if not await ensure_subscribed_message(message):
        return
    await message.answer("1 билет = 2 рублям/1 звезде. для приобретения писать @yuiimp3")


@router.message(F.chat.type == "private", F.text == "👤 Мой профиль")
async def show_my_profile(message: Message):
    if not await ensure_subscribed_message(message):
        return
    register_or_update_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
        mark_started=True,
    )
    user = get_user(message.from_user.id)
    role = get_role(message.from_user.id)
    total_msgs, day_msgs = get_message_stats(message.from_user.id)

    if role == "owner":
        text = (
            "<b>👑 Профиль владельца</b>\n\n"
            f"• Юзернейм: {user['username']}\n"
            f"• ID: <code>{user['user_id']}</code>\n"
            f"• Билетов: <b>{user['tickets']}</b>\n"
            f"• Сообщений за сутки: <b>{day_msgs}</b>\n"
            f"• Сообщений за всё время: <b>{total_msgs}</b>"
        )
    elif role == "admin":
        text = (
            "<b>👤 Профиль администратора</b>\n\n"
            f"• Юзернейм: {user['username']}\n"
            f"• ID: <code>{user['user_id']}</code>\n"
            f"• Канал: {user['channel_link']}\n"
            f"• Билетов: <b>{user['tickets']}</b>\n"
            f"• Сообщений за сутки: <b>{day_msgs}</b>\n"
            f"• Сообщений за всё время: <b>{total_msgs}</b>"
        )
    else:
        text = (
            "<b>👤 Ваш профиль</b>\n\n"
            f"• Юзернейм: {user['username']}\n"
            f"• Билетов: <b>{user['tickets']}</b>\n"
            f"• Сообщений за сутки: <b>{day_msgs}</b>\n"
            f"• Сообщений за всё время: <b>{total_msgs}</b>"
        )
    await message.answer(text, parse_mode="HTML")


@router.message(F.chat.type == "private", F.text == "📜 История выигрышей")
async def show_win_history(message: Message):
    if not await ensure_subscribed_message(message):
        return
    user_id = message.from_user.id
    role = get_role(user_id)

    if role == "owner":
        wins = get_wins(user_id=None, limit=20)
        title = "<b>📜 История выигрышей (последние 20):</b>\n"
    else:
        wins = get_wins(user_id=user_id, limit=10)
        title = "<b>📜 Ваша история выигрышей (последние 10):</b>\n"

    if not wins:
        await message.answer("История выигрышей пока пуста.")
        return

    lines = [title]
    for w in wins:
        prize_str = f" | Приз: <b>{w['prize']}</b>" if w["prize"] else ""
        if role == "owner":
            lines.append(
                f"• {w['created_at']} — {w['username']} (<code>{w['user_id']}</code>, {w['role']})\n"
                f"  Сторона: {w['choice']}{prize_str}"
            )
        else:
            lines.append(f"• {w['created_at']} — победа ({w['choice']}){prize_str}")

    await message.answer("\n".join(lines), parse_mode="HTML")


# ================= ФУНКЦИОНАЛ АДМИНА (ССЫЛКА НА КАНАЛ) =================
@router.message(F.chat.type == "private", F.text == "🔗 Изменить канал")
async def ask_channel_link(message: Message, state: FSMContext):
    if not await ensure_subscribed_message(message):
        return
    if get_role(message.from_user.id) != "admin":
        return
    await state.set_state(AdminStates.waiting_channel_link)
    await message.answer(
        "Отправьте ссылку на ваш Telegram-канал (например, `https://t.me/mychannel`):",
        parse_mode="Markdown",
    )


@router.message(AdminStates.waiting_channel_link)
async def save_channel_link(message: Message, state: FSMContext):
    link = message.text.strip()
    update_channel_link(message.from_user.id, link)
    await state.clear()
    await message.answer(f"✅ Ссылка на канал обновлена: {link}")


# ================= ФУНКЦИОНАЛ ВЛАДЕЛЬЦА =================
@router.message(F.chat.type == "private", F.text == "➕ Добавить админа")
async def ask_add_admin(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    await state.set_state(AdminStates.waiting_add_admin_id)
    await message.answer("Введите Telegram ID пользователя, которого хотите сделать администратором:")


@router.message(AdminStates.waiting_add_admin_id)
async def process_add_admin(message: Message, state: FSMContext):
    if not message.text.isdigit():
        await message.answer("❌ ID должен быть числом. Попробуйте ещё раз:")
        return
    target_id = int(message.text)
    if target_id == OWNER_ID:
        await message.answer("Вы уже Владелец.")
        await state.clear()
        return
    set_role(target_id, "admin")
    await state.clear()
    await message.answer(f"✅ Пользователь <code>{target_id}</code> назначен администратором.", parse_mode="HTML")
    try:
        await bot.send_message(
            target_id,
            "🎉 Вам выдана роль <b>Администратора</b>! Нажмите /start для обновления меню.",
            parse_mode="HTML",
        )
    except Exception:
        pass


@router.message(F.chat.type == "private", F.text == "➖ Удалить админа")
async def ask_remove_admin(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    await state.set_state(AdminStates.waiting_remove_admin_id)
    await message.answer("Введите Telegram ID администратора, которого хотите удалить:")


@router.message(AdminStates.waiting_remove_admin_id)
async def process_remove_admin(message: Message, state: FSMContext):
    if not message.text.isdigit():
        await message.answer("❌ ID должен быть числом. Попробуйте ещё раз:")
        return
    target_id = int(message.text)
    set_role(target_id, "user")
    await state.clear()
    await message.answer(f"✅ Пользователь <code>{target_id}</code> удалён из администраторов.", parse_mode="HTML")


@router.message(F.chat.type == "private", F.text == "👑 Профили админов")
async def list_admin_profiles(message: Message):
    if message.from_user.id != OWNER_ID:
        return
    admins = get_all_admins()
    if not admins:
        await message.answer("Список администраторов пуст.")
        return

    lines = ["<b>📋 Профили всех администраторов:</b>\n"]
    for a in admins:
        total_msgs, day_msgs = get_message_stats(a["user_id"])
        lines.append(
            f"• ID: <code>{a['user_id']}</code> | {a['username']}\n"
            f"  Канал: {a['channel_link']}\n"
            f"  Билетов: <b>{a['tickets']}</b>\n"
            f"  Сообщений: <b>{day_msgs}</b> за сутки / <b>{total_msgs}</b> всего\n"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(F.chat.type == "private", F.text == "📢 Рассылка админам")
async def ask_broadcast_admins(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    await state.set_state(AdminStates.waiting_broadcast_admins_text)
    await message.answer("Отправьте сообщение, которое нужно разослать всем администраторам:")


@router.message(AdminStates.waiting_broadcast_admins_text)
async def process_broadcast_admins(message: Message, state: FSMContext):
    admins = get_all_admins()
    await state.clear()
    if not admins:
        await message.answer("Нет администраторов для рассылки.")
        return

    sent = 0
    for a in admins:
        try:
            await bot.send_message(
                a["user_id"],
                f"📢 <b>Сообщение от владельца:</b>\n\n{message.text}",
                parse_mode="HTML",
            )
            sent += 1
        except Exception:
            pass
    await message.answer(f"✅ Рассылка админам завершена. Доставлено: {sent} из {len(admins)}.")


@router.message(F.chat.type == "private", F.text == "📣 Рассылка всем")
async def ask_broadcast_all(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    await state.set_state(AdminStates.waiting_broadcast_all_text)
    await message.answer("Отправьте сообщение, которое нужно разослать ВСЕМ пользователям бота:")


@router.message(AdminStates.waiting_broadcast_all_text)
async def process_broadcast_all(message: Message, state: FSMContext):
    users = get_started_users()
    await state.clear()
    if not users:
        await message.answer("Нет пользователей для рассылки.")
        return

    sent = 0
    for u in users:
        try:
            await bot.send_message(
                u["user_id"],
                f"📣 <b>Сообщение от владельца:</b>\n\n{message.text}",
                parse_mode="HTML",
            )
            sent += 1
        except Exception:
            pass
    await message.answer(f"✅ Рассылка всем завершена. Доставлено: {sent} из {len(users)}.")


@router.message(F.chat.type == "private", F.text == "💬 Написать в чаты")
async def ask_broadcast_chats(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    groups = get_all_groups()
    if not groups:
        await message.answer("Бот пока не добавлен ни в один чат (или там ещё не было сообщений).")
        return
    await state.set_state(AdminStates.waiting_broadcast_chats_text)
    await message.answer(f"Отправьте сообщение (текст, фото и т.д.), которое бот перешлёт во все чаты ({len(groups)} шт.):")


@router.message(AdminStates.waiting_broadcast_chats_text)
async def process_broadcast_chats(message: Message, state: FSMContext):
    groups = get_all_groups()
    await state.clear()
    if not groups:
        await message.answer("Список чатов пуст.")
        return

    sent = 0
    for chat_id in groups:
        try:
            await message.copy_to(chat_id=chat_id)
            sent += 1
        except Exception:
            pass
    await message.answer(f"✅ Сообщение отправлено в чаты: {sent} из {len(groups)}.")


@router.message(F.chat.type == "private", F.text == "🎟 Выдать билеты")
async def ask_ticket_user(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    await state.set_state(AdminStates.waiting_ticket_user_id)
    await message.answer("Введите Telegram ID пользователя или администратора, которому хотите выдать билеты:")


@router.message(AdminStates.waiting_ticket_user_id)
async def ask_ticket_amount(message: Message, state: FSMContext):
    if not message.text.isdigit():
        await message.answer("❌ ID должен быть числом. Попробуйте ещё раз:")
        return
    target_id = int(message.text)
    if not get_user(target_id):
        await message.answer("❌ Этот пользователь ещё не появлялся в базе бота.")
        await state.clear()
        return
    await state.update_data(target_id=target_id)
    await state.set_state(AdminStates.waiting_ticket_amount)
    await message.answer("Введите количество билетов для начисления (целое число):")


@router.message(AdminStates.waiting_ticket_amount)
async def process_ticket_amount(message: Message, state: FSMContext):
    try:
        amount = int(message.text)
    except ValueError:
        await message.answer("❌ Введите целое число:")
        return

    data = await state.get_data()
    target_id = data["target_id"]
    add_tickets(target_id, amount)
    await state.clear()

    user = get_user(target_id)
    await message.answer(
        f"✅ Начислено <b>{amount}</b> билет(ов) пользователю <code>{target_id}</code>.\n"
        f"Текущий баланс: <b>{user['tickets']}</b>",
        parse_mode="HTML",
    )


# ================= МИНИ-ИГРА «МОНЕТКА» =================
@router.message(F.chat.type == "private", F.text == "🪙 Монетка")
async def start_coin_game(message: Message):
    if not await ensure_subscribed_message(message):
        return
    register_or_update_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
        mark_started=True,
    )
    user = get_user(message.from_user.id)

    if user["tickets"] < 1:
        await message.answer("❌ У вас недостаточно билетов для игры (нужен 1 билет).")
        return

    await message.answer(
        f"🪙 <b>Мини-игра «Монетка»</b>\n"
        f"Стоимость игры: <b>1 билет</b> (у вас: {user['tickets']}).\n\n"
        f"<b>Возможные призы:</b>\n"
        f"• 15 звёзд — 33%\n"
        f"• 25 звёзд — 11%\n"
        f"• 50 звёзд — 2%\n"
        f"• 100 звёзд — 0.5%\n\n"
        f"Выберите сторону:",
        parse_mode="HTML",
        reply_markup=get_coin_keyboard(),
    )


def roll_coin_prize() -> str | None:
    """
    Розыгрыш приза по шансам:
    - 100 звёзд: 0.5%  (0.0 .. 0.005)
    - 50 звёзд:  2.0%  (0.005 .. 0.025)
    - 25 звёзд: 11.0%  (0.025 .. 0.135)
    - 15 звёзд: 33.0%  (0.135 .. 0.465)
    - Проигрыш: 53.5%  (0.465 .. 1.0)
    """
    r = random.random()
    if r < 0.005:
        return "100 звёзд ⭐"
    elif r < 0.025:
        return "50 звёзд ⭐"
    elif r < 0.135:
        return "25 звёзд ⭐"
    elif r < 0.465:
        return "15 звёзд ⭐"
    return None


@router.callback_query(F.data.startswith("coin:"))
async def play_coin_game(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return

    register_or_update_user(user_id, callback.from_user.username, callback.from_user.full_name)
    user = get_user(user_id)

    if user["tickets"] < 1:
        await callback.answer("Недостаточно билетов!", show_alert=True)
        return

    # Списываем 1 билет
    add_tickets(user_id, -1)

    choice = callback.data.split(":")[1]
    prize = roll_coin_prize()
    other_side = "tails" if choice == "heads" else "heads"
    result = choice if prize else other_side

    names = {"heads": "Орёл 🦅", "tails": "Решка 🪙"}
    role = get_role(user_id)
    role_text = "Администратор" if role == "admin" else ("Владелец" if role == "owner" else "Обычный пользователь")

    if prize:
        record_win(user_id, user["username"], role_text, names[choice], prize)

        await callback.message.edit_text(
            f"Вы выбрали: <b>{names[choice]}</b>\n"
            f"Выпало: <b>{names[result]}</b>\n\n"
            f"🎉 <b>Поздравляем, вы выиграли: {prize}!</b>\n"
            f"Осталось билетов: <b>{user['tickets'] - 1}</b>",
            parse_mode="HTML",
        )
        if user_id != OWNER_ID:
            try:
                await bot.send_message(
                    OWNER_ID,
                    f"🏆 <b>Победа в мини-игре «Монетка»!</b>\n\n"
                    f"• ID: <code>{user_id}</code>\n"
                    f"• Юзернейм: {user['username']}\n"
                    f"• Роль: <b>{role_text}</b>\n"
                    f"• Приз: <b>{prize}</b>",
                    parse_mode="HTML",
                )
            except Exception:
                pass

        for chat_id in get_all_groups():
            try:
                await bot.send_message(
                    chat_id,
                    f"🎉 <b>У нас победитель в «Монетке»!</b>\n"
                    f"Игрок {user['username']} выиграл <b>{prize}</b>!",
                    parse_mode="HTML",
                )
            except Exception:
                pass
    else:
        await callback.message.edit_text(
            f"Вы выбрали: <b>{names[choice]}</b>\n"
            f"Выпало: <b>{names[result]}</b>\n\n"
            f"😔 <b>К сожалению, вы проиграли.</b>\n"
            f"Осталось билетов: <b>{user['tickets'] - 1}</b>",
            parse_mode="HTML",
        )
    await callback.answer()


# ================= СТАТИСТИКА ОБЩИТЕЛЬНОСТИ В ЧАТЕ =================
@router.message(F.chat.type.in_({"group", "supergroup"}), Command("top", "stats"))
async def cmd_chat_stats(message: Message):
    save_group(message.chat.id)
    rows = get_chat_top_stats(message.chat.id, limit=15)
    if not rows:
        await message.reply("В этом чате пока нет статистики сообщений.")
        return

    lines = ["<b>📊 Топ общительности этого чата:</b>\n"]
    for idx, r in enumerate(rows, start=1):
        name = format_display_name(r)
        lines.append(
            f"{idx}. {name} — <b>{r['total_msgs']}</b> сообщ. (за сутки: <b>{r['day_msgs']}</b>)"
        )
    await message.reply("\n".join(lines), parse_mode="HTML")


# ================= ИГРА «КАМЕНЬ, НОЖНИЦЫ, БУМАГА» В ЧАТЕ =================
@router.message(F.chat.type.in_({"group", "supergroup"}), Command("rps", "knb"))
async def cmd_rps_challenge(message: Message):
    save_group(message.chat.id)

    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply("Чтобы бросить вызов, ответьте этой командой (`/rps` или `/knb`) на сообщение другого игрока.", parse_mode="Markdown")
        return

    challenger = message.from_user
    opponent = message.reply_to_message.from_user

    if opponent.is_bot:
        await message.reply("❌ Нельзя вызывать на дуэль бота.")
        return
    if opponent.id == challenger.id:
        await message.reply("❌ Нельзя играть против самого себя.")
        return

    register_or_update_user(challenger.id, challenger.username, challenger.full_name)
    register_or_update_user(opponent.id, opponent.username, opponent.full_name)

    u_challenger = get_user(challenger.id)
    u_opponent = get_user(opponent.id)

    if not u_challenger or u_challenger["started"] != 1:
        bot_info = await bot.get_me()
        await message.reply(f"❌ Сначала нажмите /start в боте: https://t.me/{bot_info.username}")
        return
    if not u_opponent or u_opponent["started"] != 1:
        bot_info = await bot.get_me()
        await message.reply(
            f"❌ Игрок {format_display_name(u_opponent)} ещё не нажал /start в боте: https://t.me/{bot_info.username}",
            parse_mode="HTML",
        )
        return

    if u_challenger["tickets"] < 1:
        await message.reply("❌ У вас недостаточно билетов для игры (нужен минимум 1 билет).")
        return
    if u_opponent["tickets"] < 1:
        await message.reply(
            f"❌ У игрока {format_display_name(u_opponent)} недостаточно билетов для игры (нужен минимум 1 билет).",
            parse_mode="HTML",
        )
        return

    game_id = uuid.uuid4().hex[:8]
    rps_games[game_id] = {
        "chat_id": message.chat.id,
        "p1_id": challenger.id,
        "p2_id": opponent.id,
        "p1_name": format_display_name(u_challenger),
        "p2_name": format_display_name(u_opponent),
        "choices": {},
    }

    await message.reply(
        f"⚔️ <b>Вызов в «Камень, ножницы, бумагу»!</b>\n"
        f"Ставка: <b>1 билет</b> (победитель +1, проигравший -1)\n\n"
        f"• {rps_games[game_id]['p1_name']}: ⏳ выбирает...\n"
        f"• {rps_games[game_id]['p2_name']}: ⏳ выбирает...",
        parse_mode="HTML",
        reply_markup=get_rps_keyboard(game_id),
    )


@router.callback_query(F.data.startswith("rps_cancel:"))
async def cb_rps_cancel(callback: CallbackQuery):
    game_id = callback.data.split(":")[1]
    game = rps_games.get(game_id)
    if not game:
        await callback.answer("Игра уже завершена или отменена.", show_alert=True)
        return

    user_id = callback.from_user.id
    if user_id not in (game["p1_id"], game["p2_id"]):
        await callback.answer("Вы не участвуете в этой игре!", show_alert=True)
        return

    rps_games.pop(game_id, None)
    await callback.message.edit_text("❌ Дуэль в «Камень, ножницы, бумагу» отменена.")
    await callback.answer()


@router.callback_query(F.data.startswith("rps:"))
async def cb_rps_move(callback: CallbackQuery):
    _, game_id, move = callback.data.split(":")
    game = rps_games.get(game_id)
    if not game:
        await callback.answer("Эта игра уже завершена.", show_alert=True)
        return

    user_id = callback.from_user.id
    if user_id not in (game["p1_id"], game["p2_id"]):
        await callback.answer("Эта дуэль не для вас!", show_alert=True)
        return

    if user_id in game["choices"]:
        await callback.answer("Вы уже сделали свой выбор!", show_alert=True)
        return

    game["choices"][user_id] = move
    await callback.answer("Ваш выбор принят!")

    # Если второй игрок ещё не выбрал — обновляем статус
    if len(game["choices"]) < 2:
        p1_status = "✅ выбрал" if game["p1_id"] in game["choices"] else "⏳ выбирает..."
        p2_status = "✅ выбрал" if game["p2_id"] in game["choices"] else "⏳ выбирает..."
        await callback.message.edit_text(
            f"⚔️ <b>Дуэль «Камень, ножницы, бумага»!</b>\n"
            f"Ставка: <b>1 билет</b>\n\n"
            f"• {game['p1_name']}: {p1_status}\n"
            f"• {game['p2_name']}: {p2_status}",
            parse_mode="HTML",
            reply_markup=get_rps_keyboard(game_id),
        )
        return

    # Оба игрока сделали выбор — завершаем игру
    rps_games.pop(game_id, None)

    u1 = get_user(game["p1_id"])
    u2 = get_user(game["p2_id"])
    if not u1 or not u2 or u1["tickets"] < 1 or u2["tickets"] < 1:
        await callback.message.edit_text("❌ Игра отменена: у одного из игроков закончились билеты.")
        return

    m1 = game["choices"][game["p1_id"]]
    m2 = game["choices"][game["p2_id"]]
    move_names = {
        "rock": "🪨 Камень",
        "scissors": "✂️ Ножницы",
        "paper": "📄 Бумага",
    }

    header = (
        f"⚔️ <b>Итоги «Камень, ножницы, бумага»:</b>\n\n"
        f"• {game['p1_name']}: {move_names[m1]}\n"
        f"• {game['p2_name']}: {move_names[m2]}\n\n"
    )

    if m1 == m2:
        await callback.message.edit_text(
            header + "🤝 <b>Ничья!</b> Билеты остаются у игроков.",
            parse_mode="HTML",
        )
        return

    p1_wins = (
        (m1 == "rock" and m2 == "scissors")
        or (m1 == "scissors" and m2 == "paper")
        or (m1 == "paper" and m2 == "rock")
    )

    if p1_wins:
        winner_id, loser_id = game["p1_id"], game["p2_id"]
        winner_name, loser_name = game["p1_name"], game["p2_name"]
    else:
        winner_id, loser_id = game["p2_id"], game["p1_id"]
        winner_name, loser_name = game["p2_name"], game["p1_name"]

    add_tickets(winner_id, 1)
    add_tickets(loser_id, -1)

    w_user = get_user(winner_id)
    l_user = get_user(loser_id)

    await callback.message.edit_text(
        header
        + f"🏆 Победитель: <b>{winner_name}</b> (+1 билет, баланс: {w_user['tickets']})\n"
        + f"😔 Проигравший: <b>{loser_name}</b> (-1 билет, баланс: {l_user['tickets']})",
        parse_mode="HTML",
    )


# ================= ПОДСЧЁТ СООБЩЕНИЙ В ЧАТЕ (ДЛЯ ВСЕХ, С АНТИФЛУДОМ) =================
@router.message(F.chat.type.in_({"group", "supergroup"}) & F.text)
async def track_group_message(message: Message):
    save_group(message.chat.id)

    if not message.from_user or message.from_user.is_bot:
        return

    # Команды не засчитываем в общительность
    if message.text.strip().startswith("/"):
        return

    user_id = message.from_user.id

    # Антифлуд: не раньше 0.5 сек после предыдущего сообщения от этого пользователя
    now = time.monotonic()
    last_time = last_message_time.get(user_id, 0.0)
    if now - last_time < ANTIFLOOD_SECONDS:
        return

    last_message_time[user_id] = now
    # Засчитываем сообщения ВСЕМ участникам, даже тем, кто не нажал /start
    register_or_update_user(
        user_id,
        message.from_user.username,
        message.from_user.full_name,
        mark_started=False,
    )
    total_msgs = record_message(user_id, message.chat.id)

    # Начисление 1 билета за каждые 100 сообщений
    if total_msgs > 0 and total_msgs % MESSAGES_PER_TICKET == 0:
        add_tickets(user_id, 1)
        user = get_user(user_id)
        if user and user["started"] == 1:
            try:
                await bot.send_message(
                    user_id,
                    f"🎟 <b>Поздравляем!</b> Вы написали <b>{total_msgs}</b> сообщений в чатах.\n"
                    f"Вам начислен <b>+1 билет</b>! Текущий баланс: <b>{user['tickets']}</b>.",
                    parse_mode="HTML",
                )
            except Exception:
                pass


# ================= ФОНОВАЯ ВЫДАЧА +1 БИЛЕТА КАЖДЫЕ 24 ЧАСА =================
async def daily_tickets_loop():
    while True:
        try:
            now_ts = int(time.time())
            with sqlite3.connect(DB_PATH) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT user_id, tickets
                    FROM users
                    WHERE started = 1
                      AND last_daily_ticket > 0
                      AND (? - last_daily_ticket) >= ?
                    """,
                    (now_ts, DAILY_BONUS_SECONDS),
                )
                due_users = cursor.fetchall()

                for u in due_users:
                    new_tickets = u["tickets"] + 1
                    cursor.execute(
                        "UPDATE users SET tickets = ?, last_daily_ticket = ? WHERE user_id = ?",
                        (new_tickets, now_ts, u["user_id"]),
                    )
                conn.commit()

            for u in due_users:
                try:
                    await bot.send_message(
                        u["user_id"],
                        f"🎁 <b>Ежедневный бонус!</b>\n"
                        f"Прошло 24 часа — вам начислен <b>+1 билет</b>!\n"
                        f"Текущий баланс: <b>{u['tickets'] + 1}</b>.",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
        except Exception as e:
            logging.error(f"Ошибка в daily_tickets_loop: {e}")

        await asyncio.sleep(60)


# ================= ЗАПУСК =================
async def main():
    init_db()
    dp.include_router(router)
    asyncio.create_task(daily_tickets_loop())
    print("Бот запущен...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
