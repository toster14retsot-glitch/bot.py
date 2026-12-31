import asyncio
import logging
import os
import random
import sqlite3
import time
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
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
REQUIRED_CHANNEL = "@yuiimp3_stars"
REQUIRED_CHANNEL_URL = "https://t.me/yuiimp3_stars"
# ================================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()

# Словарь для хранения времени последнего засчитанного сообщения (антифлуд)
last_message_time: dict[int, float] = {}

# ================= РАБОТА С БАЗОЙ ДАННЫХ =================
def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                role TEXT DEFAULT 'user',
                tickets INTEGER DEFAULT 0,
                channel_link TEXT DEFAULT 'Не указана'
            )
        """)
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
        # Миграция для старых баз данных без колонки prize
        cursor.execute("PRAGMA table_info(wins)")
        cols = [row[1] for row in cursor.fetchall()]
        if "prize" not in cols:
            cursor.execute("ALTER TABLE wins ADD COLUMN prize TEXT DEFAULT ''")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                created_at INTEGER
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS groups (
                chat_id INTEGER PRIMARY KEY
            )
        """)
        conn.commit()

def register_or_update_user(user_id: int, username: str | None):
    uname = f"@{username}" if username else "Без юзернейма"
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        if row:
            cursor.execute(
                "UPDATE users SET username = ? WHERE user_id = ?",
                (uname, user_id),
            )
        else:
            role = "owner" if user_id == OWNER_ID else "user"
            cursor.execute(
                "INSERT INTO users (user_id, username, role, tickets) VALUES (?, ?, ?, 0)",
                (user_id, uname, role),
            )
        conn.commit()

def get_user(user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        return cursor.fetchone()

def get_all_users():
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users")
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
                "INSERT INTO users (user_id, username, role, tickets) VALUES (?, 'Неизвестен', ?, 0)",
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
            cursor.execute(
                "SELECT * FROM wins ORDER BY id DESC LIMIT ?",
                (limit,),
            )
        else:
            cursor.execute(
                "SELECT * FROM wins WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            )
        return cursor.fetchall()

def record_message(user_id: int) -> int:
    """Сохраняет сообщение и возвращает общее количество сообщений пользователя."""
    now_ts = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO messages (user_id, created_at) VALUES (?, ?)",
            (user_id, now_ts),
        )
        cursor.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id = ?",
            (user_id,),
        )
        total = cursor.fetchone()[0]
        conn.commit()
        return total

def get_message_stats(user_id: int) -> tuple[int, int]:
    day_ago = int(time.time()) - 86400
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id = ?",
            (user_id,),
        )
        total = cursor.fetchone()[0]
        cursor.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id = ? AND created_at >= ?",
            (user_id, day_ago),
        )
        last_day = cursor.fetchone()[0]
        return total, last_day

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

# ================= ОБЩИЕ ХЭНДЛЕРЫ =================
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    register_or_update_user(message.from_user.id, message.from_user.username)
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
        register_or_update_user(callback.from_user.id, callback.from_user.username)
        role = get_role(callback.from_user.id)
        await callback.message.delete()
        await callback.message.answer(
            "✅ Подписка подтверждена! Выберите действие в меню ниже:",
            reply_markup=get_main_menu(role),
        )
        await callback.answer()
    else:
        await callback.answer("❌ Вы ещё не подписаны на канал!", show_alert=True)

@router.message(F.text == "🛒 Купить билеты")
async def buy_tickets(message: Message):
    if not await ensure_subscribed_message(message):
        return
    await message.answer("1 билет = 2 рублям/1 звезде. для приобретения писать @yuiimp3")

@router.message(F.text == "👤 Мой профиль")
async def show_my_profile(message: Message):
    if not await ensure_subscribed_message(message):
        return
    register_or_update_user(message.from_user.id, message.from_user.username)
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

@router.message(F.text == "📜 История выигрышей")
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
@router.message(F.text == "🔗 Изменить канал")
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
@router.message(F.text == "➕ Добавить админа")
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

@router.message(F.text == "➖ Удалить админа")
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

@router.message(F.text == "👑 Профили админов")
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

@router.message(F.text == "📢 Рассылка админам")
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

@router.message(F.text == "📣 Рассылка всем")
async def ask_broadcast_all(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    await state.set_state(AdminStates.waiting_broadcast_all_text)
    await message.answer("Отправьте сообщение, которое нужно разослать ВСЕМ пользователям бота:")

@router.message(AdminStates.waiting_broadcast_all_text)
async def process_broadcast_all(message: Message, state: FSMContext):
    users = get_all_users()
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

@router.message(F.text == "🎟 Выдать билеты")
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
        await message.answer("❌ Этот пользователь ещё не запускал бота.")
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
@router.message(F.text == "🪙 Монетка")
async def start_coin_game(message: Message):
    if not await ensure_subscribed_message(message):
        return
    register_or_update_user(message.from_user.id, message.from_user.username)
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

    register_or_update_user(user_id, callback.from_user.username)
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
        # Сохраняем победу в историю
        record_win(user_id, user["username"], role_text, names[choice], prize)

        await callback.message.edit_text(
            f"Вы выбрали: <b>{names[choice]}</b>\n"
            f"Выпало: <b>{names[result]}</b>\n\n"
            f"🎉 <b>Поздравляем, вы выиграли: {prize}!</b>\n"
            f"Осталось билетов: <b>{user['tickets'] - 1}</b>",
            parse_mode="HTML",
        )
        # Уведомление владельцу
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

        # Уведомление во все добавленные чаты (группы)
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

# ================= ПОДСЧЁТ СООБЩЕНИЙ В ЧАТЕ (С АНТИФЛУДОМ И НАГРАДОЙ) =================
@router.message(F.chat.type.in_({"group", "supergroup"}) & F.text)
async def track_group_message(message: Message):
    # Запоминаем чат, чтобы присылать туда уведомления о выигрышах
    save_group(message.chat.id)

    if not message.from_user or message.from_user.is_bot:
        return

    user_id = message.from_user.id
    # Считаем только тех, кто нажал /start в боте
    if not get_user(user_id):
        return

    # Антифлуд: не раньше 0.5 сек после предыдущего сообщения от этого пользователя
    now = time.monotonic()
    last_time = last_message_time.get(user_id, 0.0)
    if now - last_time < ANTIFLOOD_SECONDS:
        return

    last_message_time[user_id] = now
    register_or_update_user(user_id, message.from_user.username)
    total_msgs = record_message(user_id)

    # Начисление 1 билета за каждые 100 сообщений
    if total_msgs > 0 and total_msgs % MESSAGES_PER_TICKET == 0:
        add_tickets(user_id, 1)
        user = get_user(user_id)
        try:
            await bot.send_message(
                user_id,
                f"🎟 <b>Поздравляем!</b> Вы написали <b>{total_msgs}</b> сообщений в чате.\n"
                f"Вам начислен <b>+1 билет</b>! Текущий баланс: <b>{user['tickets']}</b>.",
                parse_mode="HTML",
            )
        except Exception:
            pass

# ================= ЗАПУСК =================
async def main():
    init_db()
    dp.include_router(router)
    print("Бот запущен...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
