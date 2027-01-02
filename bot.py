import asyncio
import html
import logging
import os
import random
import re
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
DAILY_BONUS_SECONDS = 86400  # 24 часа
REQUIRED_CHANNEL = "@yuiimp3_stars"
REQUIRED_CHANNEL_URL = "https://t.me/yuiimp3_stars"
FREE_GAME_FOOTER = "\n\nЖми старт в боте @yuiimp3, чтобы играть на максимум"

# Настройки реферальной системы
REFERRAL_REWARD_TICKETS = 1   # билетов пригласившему за 1 друга
REFERRAL_REWARD_COINS = 25    # монет пригласившему за 1 друга
REFERRAL_NEW_USER_COINS = 15  # приветственный бонус монет приглашённому другу

# Настройки игры «Альянс»
STARTING_COINS = 50
SAWMILL_CYCLE_SECONDS = 300       # 5 минут
MINE_COOLDOWN_SECONDS = 900       # 15 минут
FORGE_SMELT_SECONDS = 300         # 5 минут
EXPEDITION_DURATION_SECONDS = 300 # 5 минут
EXPEDITION_ENERGY_COST = 10       # 10 энергии на поход
ENERGY_REGEN_PER_UNIT_SECONDS = 120  # 1 энергия за 2 минуты (10 энергии за 20 минут)
MAX_BUILDING_LEVEL = 10

ARMORS = {
    "wood": {
        "name": "Деревянная броня",
        "emoji": "🪵",
        "defense": 10,
        "cost": {"coins": 50, "wood": 25},
    },
    "steel": {
        "name": "Стальная броня",
        "emoji": "🛡",
        "defense": 25,
        "cost": {"coins": 100, "steel": 25},
    },
    "diamond": {
        "name": "Алмазная броня",
        "emoji": "💎",
        "defense": 50,
        "cost": {"coins": 500, "diamonds": 50},
    },
}

WEAPONS = {
    "wood_sword": {
        "name": "Деревянный меч",
        "emoji": "🗡",
        "damage": 10,
        "cost": {"coins": 25, "wood": 10},
    },
    "bow": {
        "name": "Лук",
        "emoji": "🏹",
        "damage": 15,
        "cost": {"coins": 35, "wood": 10},
    },
    "steel_sword": {
        "name": "Стальной меч",
        "emoji": "⚔️",
        "damage": 25,
        "cost": {"coins": 75, "steel": 25},
    },
    "diamond_sword": {
        "name": "Алмазный меч",
        "emoji": "💎🗡",
        "damage": 200,
        "cost": {"coins": 500, "steel": 10, "diamonds": 25},
    },
}

RESOURCE_NAMES = {
    "coins": "монет",
    "wood": "дерева",
    "stone": "камня",
    "coal": "угля",
    "iron": "железа",
    "steel": "стали",
    "diamonds": "алмазов",
}

MINE_RESOURCES = {
    "coal": {"name": "Уголь", "emoji": "🪨", "chance": 35.0, "min": 3, "max": 10},
    "stone": {"name": "Камень", "emoji": "🧱", "chance": 35.0, "min": 3, "max": 10},
    "iron": {"name": "Железо", "emoji": "⛓", "chance": 20.0, "min": 2, "max": 5},
    "diamonds": {"name": "Алмаз", "emoji": "💎", "chance": 10.0, "min": 1, "max": 1},
}
# ================================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()

# Антифлуд: время последнего засчитанного сообщения от пользователя
last_message_time: dict[int, float] = {}

# Активные игры «Камень, ножницы, бумага» в чатах
rps_games: dict[str, dict] = {}

# Активные игры «Крестики-нолики» в чатах
ttt_games: dict[str, dict] = {}

# ================= ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ =================
def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    mins, secs = divmod(seconds, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours} ч {mins} мин {secs} сек"
    if mins > 0:
        return f"{mins} мин {secs} сек"
    return f"{secs} сек"

def format_cost(cost: dict[str, int]) -> str:
    parts = [f"{amount} {RESOURCE_NAMES[res]}" for res, amount in cost.items() if amount > 0]
    return ", ".join(parts)

def get_sawmill_cost(target_level: int) -> dict[str, int]:
    return {"coins": 25 * (2 ** (target_level - 1))}

def get_sawmill_yield(level: int) -> int:
    return 1 * (2 ** (level - 1))

def get_mine_cost(target_level: int) -> dict[str, int]:
    mult = 2 ** (target_level - 1)
    return {"coins": 25 * mult, "wood": 25 * mult}

def get_mine_mult(level: int) -> int:
    return 2 ** (level - 1)

def get_forge_cost(target_level: int) -> dict[str, int]:
    mult = 2 ** (target_level - 1)
    return {"coins": 35 * mult, "wood": 25 * mult, "coal": 10 * mult}

def get_forge_inputs(level: int) -> dict[str, int]:
    mult = 2 ** (level - 1)
    return {"coal": 6 * mult, "iron": 3 * mult}

def get_forge_output_range(level: int) -> tuple[int, int]:
    mult = 2 ** (level - 1)
    return (1 * mult, 2 * mult)

def parse_user_identifier(raw: str | None) -> tuple[str | None, int | str | None]:
    """
    Разбирает ввод пользователя: числовой Telegram ID, @юзернейм или ссылку t.me/username.
    Возвращает ("id", int_id), ("username", "@username") или (None, None).
    """
    if not raw:
        return None, None
    text = raw.strip()
    if text.isdigit():
        return "id", int(text)
    m = re.fullmatch(r"(?:https?://)?t\.me/([A-Za-z0-9_]{3,32})/?", text, flags=re.IGNORECASE)
    if m:
        return "username", f"@{m.group(1)}"
    if text.startswith("@"):
        uname = text[1:].strip()
        if re.fullmatch(r"[A-Za-z0-9_]{3,32}", uname):
            return "username", f"@{uname}"
    return None, None

def extract_text_mention_user(message: Message):
    """
    Извлекает пользователя из entity типа text_mention (упоминание без @юзернейма)
    и возвращает (User, текст_без_упоминания) с корректным учётом UTF-16 смещений.
    """
    if not message.text or not message.entities:
        return None, None
    for ent in message.entities:
        if ent.type == "text_mention" and ent.user:
            encoded = message.text.encode("utf-16-le")
            start = ent.offset * 2
            end = (ent.offset + ent.length) * 2
            cleaned = (
                encoded[:start].decode("utf-16-le", errors="ignore")
                + " "
                + encoded[end:].decode("utf-16-le", errors="ignore")
            )
            return ent.user, cleaned
    return None, None

def format_user_label(user_row, fallback_id: int | None = None) -> str:
    if user_row:
        uname = html.escape(user_row["username"] or "Без юзернейма")
        return f"{uname} (<code>{user_row['user_id']}</code>)"
    return f"<code>{fallback_id}</code>"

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
                last_daily_ticket INTEGER DEFAULT 0,
                referred_by INTEGER DEFAULT 0,
                referral_count INTEGER DEFAULT 0,
                referral_rewarded INTEGER DEFAULT 0
            )
        """)
        cursor.execute("PRAGMA table_info(users)")
        user_cols = [row[1] for row in cursor.fetchall()]
        if "full_name" not in user_cols:
            cursor.execute("ALTER TABLE users ADD COLUMN full_name TEXT DEFAULT ''")
        if "started" not in user_cols:
            cursor.execute("ALTER TABLE users ADD COLUMN started INTEGER DEFAULT 1")
        if "last_daily_ticket" not in user_cols:
            cursor.execute(f"ALTER TABLE users ADD COLUMN last_daily_ticket INTEGER DEFAULT {now_ts}")
        if "referred_by" not in user_cols:
            cursor.execute("ALTER TABLE users ADD COLUMN referred_by INTEGER DEFAULT 0")
        if "referral_count" not in user_cols:
            cursor.execute("ALTER TABLE users ADD COLUMN referral_count INTEGER DEFAULT 0")
        if "referral_rewarded" not in user_cols:
            cursor.execute("ALTER TABLE users ADD COLUMN referral_rewarded INTEGER DEFAULT 0")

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
                chat_id INTEGER PRIMARY KEY,
                title TEXT DEFAULT '',
                username TEXT DEFAULT '',
                win_notify INTEGER DEFAULT 1
            )
        """)
        cursor.execute("PRAGMA table_info(groups)")
        group_cols = [row[1] for row in cursor.fetchall()]
        if "title" not in group_cols:
            cursor.execute("ALTER TABLE groups ADD COLUMN title TEXT DEFAULT ''")
        if "username" not in group_cols:
            cursor.execute("ALTER TABLE groups ADD COLUMN username TEXT DEFAULT ''")
        if "win_notify" not in group_cols:
            cursor.execute("ALTER TABLE groups ADD COLUMN win_notify INTEGER DEFAULT 1")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ticket_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                delta INTEGER,
                balance_after INTEGER,
                reason TEXT,
                created_at TEXT
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS coin_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                delta INTEGER,
                balance_after INTEGER,
                reason TEXT,
                created_at TEXT
            )
        """)

        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS alliance_players (
                user_id INTEGER PRIMARY KEY,
                energy INTEGER DEFAULT 100,
                max_energy INTEGER DEFAULT 100,
                hp INTEGER DEFAULT 100,
                max_hp INTEGER DEFAULT 100,
                damage INTEGER DEFAULT 1,
                defense INTEGER DEFAULT 1,
                coins INTEGER DEFAULT {STARTING_COINS},
                wood INTEGER DEFAULT 0,
                stone INTEGER DEFAULT 0,
                coal INTEGER DEFAULT 0,
                iron INTEGER DEFAULT 0,
                steel INTEGER DEFAULT 0,
                diamonds INTEGER DEFAULT 0,
                sawmill_level INTEGER DEFAULT 0,
                sawmill_last_collect INTEGER DEFAULT 0,
                mine_level INTEGER DEFAULT 0,
                mine_last_use INTEGER DEFAULT 0,
                forge_level INTEGER DEFAULT 0,
                forge_end_ts INTEGER DEFAULT 0,
                forge_pending_steel INTEGER DEFAULT 0,
                owned_armors TEXT DEFAULT '',
                equipped_armor TEXT DEFAULT '',
                owned_weapons TEXT DEFAULT '',
                equipped_weapon TEXT DEFAULT '',
                last_energy_update INTEGER DEFAULT {now_ts},
                expedition_end_ts INTEGER DEFAULT 0,
                expedition_pending_event TEXT DEFAULT ''
            )
        """)

        # Миграция колонок для alliance_players
        cursor.execute("PRAGMA table_info(alliance_players)")
        ap_cols = [row[1] for row in cursor.fetchall()]
        if "owned_weapons" not in ap_cols:
            cursor.execute("ALTER TABLE alliance_players ADD COLUMN owned_weapons TEXT DEFAULT ''")
        if "equipped_weapon" not in ap_cols:
            cursor.execute("ALTER TABLE alliance_players ADD COLUMN equipped_weapon TEXT DEFAULT ''")
        if "last_energy_update" not in ap_cols:
            cursor.execute(f"ALTER TABLE alliance_players ADD COLUMN last_energy_update INTEGER DEFAULT {now_ts}")
        if "expedition_end_ts" not in ap_cols:
            cursor.execute("ALTER TABLE alliance_players ADD COLUMN expedition_end_ts INTEGER DEFAULT 0")
        if "expedition_pending_event" not in ap_cols:
            cursor.execute("ALTER TABLE alliance_players ADD COLUMN expedition_pending_event TEXT DEFAULT ''")

        conn.commit()

def ensure_alliance_player(user_id: int):
    now_ts = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT user_id FROM alliance_players WHERE user_id = ?", (user_id,))
        if not cursor.fetchone():
            cursor.execute(
                """
                INSERT INTO alliance_players (user_id, coins, last_energy_update)
                VALUES (?, ?, ?)
                """,
                (user_id, STARTING_COINS, now_ts),
            )
            conn.commit()

def update_energy_regen(user_id: int):
    """
    Автоматически восстанавливает энергию:
    10 единиц энергии восстанавливаются за 20 минут (1 энергия за 120 секунд).
    """
    ensure_alliance_player(user_id)
    now_ts = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT energy, max_energy, last_energy_update FROM alliance_players WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        if not row:
            return
        energy, max_energy, last_upd = row[0], row[1], row[2] or now_ts
        if energy >= max_energy:
            cursor.execute("UPDATE alliance_players SET last_energy_update = ? WHERE user_id = ?", (now_ts, user_id))
            conn.commit()
            return

        elapsed = max(0, now_ts - last_upd)
        recovered = elapsed // ENERGY_REGEN_PER_UNIT_SECONDS
        if recovered > 0:
            new_energy = min(max_energy, energy + recovered)
            if new_energy >= max_energy:
                new_last = now_ts
            else:
                new_last = last_upd + (recovered * ENERGY_REGEN_PER_UNIT_SECONDS)
            cursor.execute(
                "UPDATE alliance_players SET energy = ?, last_energy_update = ? WHERE user_id = ?",
                (new_energy, new_last, user_id),
            )
            conn.commit()

def get_alliance_player(user_id: int):
    ensure_alliance_player(user_id)
    update_energy_regen(user_id)
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM alliance_players WHERE user_id = ?", (user_id,))
        return cursor.fetchone()

def get_owned_armors(player) -> list[str]:
    raw = player["owned_armors"] or ""
    return [x for x in raw.split(",") if x in ARMORS]

def get_owned_weapons(player) -> list[str]:
    raw = player["owned_weapons"] or ""
    return [x for x in raw.split(",") if x in WEAPONS]

def get_total_defense(player) -> int:
    base_def = player["defense"]
    eq = player["equipped_armor"] or ""
    if eq in ARMORS:
        return base_def + ARMORS[eq]["defense"]
    return base_def

def get_total_damage(player) -> int:
    base_dmg = player["damage"]
    eq = player["equipped_weapon"] or ""
    if eq in WEAPONS:
        return base_dmg + WEAPONS[eq]["damage"]
    return base_dmg

def add_coins(user_id: int, amount: int, reason: str = "") -> tuple[bool, int, int]:
    """
    Изменяет баланс монет игрока (не ниже 0) и пишет запись в coin_history.
    Возвращает (успех, фактическое_изменение, новый_баланс).
    """
    ensure_alliance_player(user_id)
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT coins FROM alliance_players WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        if not row:
            return False, 0, 0
        cursor.execute("SELECT username FROM users WHERE user_id = ?", (user_id,))
        u_row = cursor.fetchone()
        username = u_row[0] if (u_row and u_row[0]) else "Без юзернейма"

        old_balance = row[0]
        new_balance = max(0, old_balance + amount)
        actual_delta = new_balance - old_balance
        cursor.execute("UPDATE alliance_players SET coins = ? WHERE user_id = ?", (new_balance, user_id))
        if actual_delta != 0:
            cursor.execute(
                """
                INSERT INTO coin_history (user_id, username, delta, balance_after, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, username, actual_delta, new_balance, reason or "Изменение монет", created_at),
            )
        conn.commit()
        return True, actual_delta, new_balance

def modify_resources(user_id: int, changes: dict[str, int], reason: str = "") -> bool:
    """
    Проверяет достаточность всех отрицательных изменений и применяет изменения атомарно.
    """
    ensure_alliance_player(user_id)
    allowed_cols = set(RESOURCE_NAMES.keys())
    for col in changes:
        if col not in allowed_cols:
            return False

    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM alliance_players WHERE user_id = ?", (user_id,))
        player = cursor.fetchone()
        if not player:
            return False

        for col, delta in changes.items():
            if player[col] + delta < 0:
                return False

        sets = []
        vals = []
        for col, delta in changes.items():
            if delta != 0:
                sets.append(f"{col} = {col} + ?")
                vals.append(delta)

        if sets:
            vals.append(user_id)
            cursor.execute(f"UPDATE alliance_players SET {', '.join(sets)} WHERE user_id = ?", tuple(vals))

        if changes.get("coins", 0) != 0:
            coin_delta = changes["coins"]
            new_coins = player["coins"] + coin_delta
            cursor.execute("SELECT username FROM users WHERE user_id = ?", (user_id,))
            u_row = cursor.fetchone()
            username = u_row[0] if (u_row and u_row[0]) else "Без юзернейма"
            cursor.execute(
                """
                INSERT INTO coin_history (user_id, username, delta, balance_after, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, username, coin_delta, new_coins, reason or "Операция в Альянсе", created_at),
            )
        conn.commit()
        return True

def collect_sawmill_if_ready(user_id: int) -> tuple[int, int]:
    player = get_alliance_player(user_id)
    level = player["sawmill_level"]
    if level <= 0:
        return 0, 0
    now_ts = int(time.time())
    last_ts = player["sawmill_last_collect"]
    if last_ts <= 0:
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("UPDATE alliance_players SET sawmill_last_collect = ? WHERE user_id = ?", (now_ts, user_id))
            conn.commit()
        return 0, SAWMILL_CYCLE_SECONDS

    elapsed = max(0, now_ts - last_ts)
    cycles = elapsed // SAWMILL_CYCLE_SECONDS
    if cycles > 0:
        gain = cycles * get_sawmill_yield(level)
        new_last = last_ts + cycles * SAWMILL_CYCLE_SECONDS
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                "UPDATE alliance_players SET wood = wood + ?, sawmill_last_collect = ? WHERE user_id = ?",
                (gain, new_last, user_id),
            )
            conn.commit()
        next_in = SAWMILL_CYCLE_SECONDS - (max(0, now_ts - new_last) % SAWMILL_CYCLE_SECONDS)
        return gain, next_in

    next_in = SAWMILL_CYCLE_SECONDS - (elapsed % SAWMILL_CYCLE_SECONDS)
    return 0, next_in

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
    ensure_alliance_player(user_id)

def set_referrer_if_eligible(user_id: int, referrer_id: int) -> bool:
    """
    Привязывает пригласившего (referrer_id) к пользователю, если:
    - referrer_id != user_id
    - referrer существует в базе
    - у пользователя ещё не указан referred_by и награда не выдана
    """
    if referrer_id <= 0 or referrer_id == user_id:
        return False
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT user_id FROM users WHERE user_id = ?", (referrer_id,))
        if not cursor.fetchone():
            return False
        cursor.execute(
            "SELECT referred_by, referral_rewarded FROM users WHERE user_id = ?",
            (user_id,),
        )
        row = cursor.fetchone()
        if not row:
            return False
        if (row[0] or 0) > 0 or (row[1] or 0) == 1:
            return False
        cursor.execute(
            "UPDATE users SET referred_by = ? WHERE user_id = ?",
            (referrer_id, user_id),
        )
        conn.commit()
        return True

def claim_referral_reward(user_id: int) -> tuple[bool, int]:
    """
    Начисляет награду пригласившему и приветственный бонус новому пользователю.
    Возвращает (начислено_ли, referrer_id).
    """
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT referred_by, referral_rewarded FROM users WHERE user_id = ?",
            (user_id,),
        )
        row = cursor.fetchone()
        if not row:
            return False, 0
        referrer_id, rewarded = row[0] or 0, row[1] or 0
        if referrer_id <= 0 or rewarded == 1 or referrer_id == user_id:
            return False, 0
        cursor.execute(
            "UPDATE users SET referral_rewarded = 1 WHERE user_id = ?",
            (user_id,),
        )
        cursor.execute(
            "UPDATE users SET referral_count = referral_count + 1 WHERE user_id = ?",
            (referrer_id,),
        )
        conn.commit()

    if REFERRAL_REWARD_TICKETS > 0:
        add_tickets(referrer_id, REFERRAL_REWARD_TICKETS, reason="Реферальный бонус за приглашение друга")
    if REFERRAL_REWARD_COINS > 0:
        add_coins(referrer_id, REFERRAL_REWARD_COINS, reason="Реферальный бонус за приглашение друга")
    if REFERRAL_NEW_USER_COINS > 0:
        add_coins(user_id, REFERRAL_NEW_USER_COINS, reason="Бонус за переход по реферальной ссылке")
    return True, referrer_id

async def finalize_referral_if_pending(user_id: int, username: str | None):
    ok, referrer_id = claim_referral_reward(user_id)
    if not ok:
        return
    uname_display = html.escape(f"@{username}" if username else f"ID {user_id}")
    try:
        await bot.send_message(
            referrer_id,
            f"🎉 <b>Новый реферал!</b>\n\n"
            f"По вашей ссылке присоединился игрок {uname_display}!\n"
            f"Вам начислено:\n"
            f"• 🎟 <b>+{REFERRAL_REWARD_TICKETS} билет</b>\n"
            f"• 🪙 <b>+{REFERRAL_REWARD_COINS} монет</b>",
            parse_mode="HTML",
        )
    except Exception:
        pass

def get_invited_users(referrer_id: int, limit: int = 10):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT user_id, username, full_name
            FROM users
            WHERE referred_by = ? AND referral_rewarded = 1
            ORDER BY user_id DESC
            LIMIT ?
            """,
            (referrer_id, limit),
        )
        return cursor.fetchall()

def get_referral_leaderboard(limit: int = 10):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT user_id, username, full_name, referral_count
            FROM users
            WHERE referral_count > 0
            ORDER BY referral_count DESC, user_id ASC
            LIMIT ?
            """,
            (limit,),
        )
        return cursor.fetchall()

def get_user(user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        return cursor.fetchone()

def find_user_by_identifier(raw: str | None):
    kind, value = parse_user_identifier(raw)
    if kind == "id":
        return get_user(value)
    if kind == "username":
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT * FROM users
                WHERE LOWER(username) = LOWER(?)
                ORDER BY started DESC, user_id DESC
                LIMIT 1
                """,
                (value,),
            )
            return cursor.fetchone()
    return None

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

def save_group(chat_id: int, title: str | None = None, username: str | None = None):
    title_val = title or ""
    username_val = username or ""
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT chat_id, title, username FROM groups WHERE chat_id = ?", (chat_id,))
        row = cursor.fetchone()
        if row:
            new_title = title_val if title_val else row[1]
            new_username = username_val if username is not None else row[2]
            cursor.execute(
                "UPDATE groups SET title = ?, username = ? WHERE chat_id = ?",
                (new_title, new_username, chat_id),
            )
        else:
            cursor.execute(
                "INSERT INTO groups (chat_id, title, username, win_notify) VALUES (?, ?, ?, 1)",
                (chat_id, title_val, username_val),
            )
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

def get_win_notify_groups() -> list[int]:
    """Возвращает chat_id только тех чатов, где рассылка выигрышей звёзд в «Монетке» включена."""
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT chat_id FROM groups WHERE COALESCE(win_notify, 1) = 1")
        return [row[0] for row in cursor.fetchall()]

def set_group_win_notify(chat_id: int, enabled: bool):
    val = 1 if enabled else 0
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE groups SET win_notify = ? WHERE chat_id = ?", (val, chat_id))
        conn.commit()

def get_all_groups_info():
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM groups")
        return cursor.fetchall()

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

def add_tickets(user_id: int, amount: int, reason: str = "") -> tuple[bool, int, int]:
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT tickets, username FROM users WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        if not row:
            return False, 0, 0
        old_balance, username = row[0], row[1] or "Без юзернейма"
        new_balance = max(0, old_balance + amount)
        actual_delta = new_balance - old_balance
        cursor.execute("UPDATE users SET tickets = ? WHERE user_id = ?", (new_balance, user_id))
        if actual_delta != 0:
            cursor.execute(
                """
                INSERT INTO ticket_history (user_id, username, delta, balance_after, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, username, actual_delta, new_balance, reason or "Изменение баланса", created_at),
            )
        conn.commit()
        return True, actual_delta, new_balance

def get_ticket_history(user_id: int | None = None, limit: int = 20):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        if user_id is None:
            cursor.execute("SELECT * FROM ticket_history ORDER BY id DESC LIMIT ?", (limit,))
        else:
            cursor.execute(
                "SELECT * FROM ticket_history WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            )
        return cursor.fetchall()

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

async def can_manage_chat_notifications(chat_id: int, user_id: int) -> bool:
    """
    Проверяет, имеет ли пользователь право включать/выключать рассылку выигрышей в чате:
    - владелец бота
    - администратор бота
    - создатель или администратор этого чата
    """
    if user_id == OWNER_ID or get_role(user_id) == "admin":
        return True
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        return member.status in {"creator", "administrator"}
    except Exception:
        return False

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

def parse_stars_from_prize(prize: str | None) -> int:
    if not prize:
        return 0
    match = re.search(r"\d+", prize)
    return int(match.group()) if match else 0

def get_coin_leaderboard(limit: int = 10) -> list[dict]:
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT
                w.user_id,
                COALESCE(u.username, w.username, 'Без юзернейма') AS username,
                COALESCE(u.full_name, '') AS full_name,
                w.prize
            FROM wins w
            LEFT JOIN users u ON w.user_id = u.user_id
            """
        )
        rows = cursor.fetchall()

    stats: dict[int, dict] = {}
    for r in rows:
        uid = r["user_id"]
        if uid not in stats:
            stats[uid] = {
                "user_id": uid,
                "username": r["username"],
                "full_name": r["full_name"],
                "stars": 0,
                "wins": 0,
            }
        stats[uid]["wins"] += 1
        stats[uid]["stars"] += parse_stars_from_prize(r["prize"])

    ranked = sorted(
        stats.values(),
        key=lambda x: (-x["stars"], -x["wins"], x["user_id"]),
    )
    return ranked[:limit]

def get_pvp_leaderboard(win_reasons: tuple[str, ...], loss_reasons: tuple[str, ...], limit: int = 10) -> list[dict]:
    all_reasons = win_reasons + loss_reasons
    placeholders = ",".join("?" for _ in all_reasons)
    stats: dict[int, dict] = {}

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        for table in ("ticket_history", "coin_history"):
            cursor.execute(
                f"""
                SELECT
                    t.user_id,
                    COALESCE(u.username, t.username, 'Без юзернейма') AS username,
                    COALESCE(u.full_name, '') AS full_name,
                    t.reason
                FROM {table} t
                LEFT JOIN users u ON t.user_id = u.user_id
                WHERE t.reason IN ({placeholders})
                """,
                all_reasons,
            )
            for r in cursor.fetchall():
                uid = r["user_id"]
                if uid not in stats:
                    stats[uid] = {
                        "user_id": uid,
                        "username": r["username"],
                        "full_name": r["full_name"],
                        "wins": 0,
                        "losses": 0,
                    }
                if r["reason"] in win_reasons:
                    stats[uid]["wins"] += 1
                elif r["reason"] in loss_reasons:
                    stats[uid]["losses"] += 1

    ranked = sorted(
        stats.values(),
        key=lambda x: (-x["wins"], x["losses"], x["user_id"]),
    )
    return ranked[:limit]

def get_bot_info_stats() -> dict:
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT prize FROM wins")
        win_rows = cursor.fetchall()
        total_stars = 0
        coin_wins_count = len(win_rows)
        prize_breakdown: dict[int, int] = {}
        for r in win_rows:
            stars = parse_stars_from_prize(r["prize"])
            total_stars += stars
            if stars > 0:
                prize_breakdown[stars] = prize_breakdown.get(stars, 0) + 1

        cursor.execute(
            """
            SELECT reason, COALESCE(SUM(ABS(delta)), 0) AS spent
            FROM ticket_history
            WHERE delta < 0
              AND reason IN ('Ставка в «Монетке»', 'Проигрыш в КНБ', 'Проигрыш в Крестики-нолики')
            GROUP BY reason
            """
        )
        spent_map = {r["reason"]: r["spent"] for r in cursor.fetchall()}

        coin_spent = spent_map.get("Ставка в «Монетке»", 0)
        rps_spent = spent_map.get("Проигрыш в КНБ", 0)
        ttt_spent = spent_map.get("Проигрыш в Крестики-нолики", 0)

        cursor.execute(
            """
            SELECT reason, COALESCE(SUM(ABS(delta)), 0) AS spent
            FROM coin_history
            WHERE delta < 0
              AND reason IN ('Проигрыш в КНБ (монеты)', 'Проигрыш в Крестики-нолики (монеты)')
            GROUP BY reason
            """
        )
        c_spent_map = {r["reason"]: r["spent"] for r in cursor.fetchall()}
        rps_coins_spent = c_spent_map.get("Проигрыш в КНБ (монеты)", 0)
        ttt_coins_spent = c_spent_map.get("Проигрыш в Крестики-нолики (монеты)", 0)

        cursor.execute("SELECT COUNT(*) FROM users")
        total_users = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM users WHERE started = 1")
        started_users = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'")
        admins_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM groups")
        groups_count = cursor.fetchone()[0]
        cursor.execute("SELECT COALESCE(SUM(referral_count), 0) FROM users")
        total_referrals = cursor.fetchone()[0]

    return {
        "total_stars": total_stars,
        "coin_wins_count": coin_wins_count,
        "prize_breakdown": prize_breakdown,
        "coin_spent": coin_spent,
        "rps_spent": rps_spent,
        "ttt_spent": ttt_spent,
        "total_spent": coin_spent + rps_spent + ttt_spent,
        "rps_coins_spent": rps_coins_spent,
        "ttt_coins_spent": ttt_coins_spent,
        "total_users": total_users,
        "started_users": started_users,
        "admins_count": admins_count,
        "groups_count": groups_count,
        "total_referrals": total_referrals,
    }

def record_message(user_id: int, chat_id: int) -> int:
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

def build_leaderboard_text(game_key: str) -> str:
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    if game_key == "coin":
        rows = get_coin_leaderboard(limit=10)
        if not rows:
            return "<b>🏆 Таблица лидеров — Монетка</b>\n\nПока нет победителей."
        lines = ["<b>🏆 Таблица лидеров — Монетка (топ 10):</b>\n"]
        for idx, r in enumerate(rows, start=1):
            prefix = medals.get(idx, f"{idx}.")
            name = format_display_name(r)
            lines.append(
                f"{prefix} {name} — <b>{r['stars']} ⭐</b> (побед: <b>{r['wins']}</b>)"
            )
        return "\n".join(lines)

    if game_key == "rps":
        rows = get_pvp_leaderboard(
            ("Победа в КНБ", "Победа в КНБ (монеты)"),
            ("Проигрыш в КНБ", "Проигрыш в КНБ (монеты)"),
            limit=10,
        )
        if not rows:
            return "<b>🏆 Таблица лидеров — КНБ</b>\n\nПока никто не играл в КНБ."
        lines = ["<b>🏆 Таблица лидеров — КНБ (топ 10):</b>\n"]
        for idx, r in enumerate(rows, start=1):
            prefix = medals.get(idx, f"{idx}.")
            name = format_display_name(r)
            lines.append(
                f"{prefix} {name} — побед: <b>{r['wins']}</b> | поражений: <b>{r['losses']}</b>"
            )
        return "\n".join(lines)

    rows = get_pvp_leaderboard(
        ("Победа в Крестики-нолики", "Победа в Крестики-нолики (монеты)"),
        ("Проигрыш в Крестики-нолики", "Проигрыш в Крестики-нолики (монеты)"),
        limit=10,
    )
    if not rows:
        return "<b>🏆 Таблица лидеров — Крестики-нолики</b>\n\nПока никто не играл в Крестики-нолики."
    lines = ["<b>🏆 Таблица лидеров — Крестики-нолики (топ 10):</b>\n"]
    for idx, r in enumerate(rows, start=1):
        prefix = medals.get(idx, f"{idx}.")
        name = format_display_name(r)
        lines.append(
            f"{prefix} {name} — побед: <b>{r['wins']}</b> | поражений: <b>{r['losses']}</b>"
        )
    return "\n".join(lines)

async def build_chats_list_text() -> str:
    groups = get_all_groups_info()
    if not groups:
        return "Бот пока не добавлен ни в один чат."

    lines = ["<b>💬 Список чатов, где добавлен бот:</b>\n"]
    for idx, g in enumerate(groups, start=1):
        chat_id = g["chat_id"]
        title = g["title"] or f"Чат {chat_id}"
        username = g["username"] or ""
        invite_link = ""
        try:
            chat = await bot.get_chat(chat_id)
            if chat.title:
                title = chat.title
            username = chat.username or ""
            invite_link = chat.invite_link or ""
            save_group(chat_id, title, username)
        except Exception:
            pass

        safe_title = html.escape(title)
        if username:
            lines.append(f"{idx}. <a href=\"https://t.me/{username}\">{safe_title}</a> (@{username})")
        elif invite_link:
            lines.append(f"{idx}. <a href=\"{html.escape(invite_link)}\">{safe_title}</a>")
        else:
            lines.append(f"{idx}. {safe_title}")

    return "\n".join(lines)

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
    waiting_take_ticket_user_id = State()
    waiting_take_ticket_amount = State()
    waiting_give_all_tickets_amount = State()
    waiting_give_coin_user_id = State()
    waiting_give_coin_amount = State()
    waiting_take_coin_user_id = State()
    waiting_take_coin_amount = State()
    waiting_channel_link = State()

# ================= КЛАВИАТУРЫ =================
def get_main_menu(role: str) -> ReplyKeyboardMarkup:
    if role == "owner":
        buttons = [
            [KeyboardButton(text="⚔️ Альянс")],
            [KeyboardButton(text="👤 Мой профиль"), KeyboardButton(text="👥 Рефералы")],
            [KeyboardButton(text="🎟 Билеты"), KeyboardButton(text="🛒 Купить билеты")],
            [KeyboardButton(text="🎮 Мини-игры"), KeyboardButton(text="💬 Список чатов")],
            [KeyboardButton(text="📊 История билетов"), KeyboardButton(text="📜 История выигрышей")],
            [KeyboardButton(text="📢 Рассылка админам"), KeyboardButton(text="📣 Рассылка всем")],
            [KeyboardButton(text="💬 Написать в чаты"), KeyboardButton(text="ℹ️ Информация по боту")],
            [KeyboardButton(text="👑 Профили админов")],
            [KeyboardButton(text="➕ Добавить админа"), KeyboardButton(text="➖ Удалить админа")],
        ]
    elif role == "admin":
        buttons = [
            [KeyboardButton(text="⚔️ Альянс")],
            [KeyboardButton(text="👤 Мой профиль"), KeyboardButton(text="👥 Рефералы")],
            [KeyboardButton(text="🔗 Изменить канал"), KeyboardButton(text="🛒 Купить билеты")],
            [KeyboardButton(text="🎮 Мини-игры"), KeyboardButton(text="💬 Список чатов")],
            [KeyboardButton(text="📊 История билетов"), KeyboardButton(text="📜 История выигрышей")],
        ]
    else:
        buttons = [
            [KeyboardButton(text="⚔️ Альянс")],
            [KeyboardButton(text="👤 Мой профиль"), KeyboardButton(text="👥 Рефералы")],
            [KeyboardButton(text="🎮 Мини-игры"), KeyboardButton(text="🛒 Купить билеты")],
            [KeyboardButton(text="📊 История билетов"), KeyboardButton(text="📜 История выигрышей")],
            [KeyboardButton(text="💬 Список чатов")],
        ]
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)

def get_referral_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏆 Топ рефоводов", callback_data="ref:top")],
    ])

def get_referral_top_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад к рефералам", callback_data="ref:menu")],
    ])

def get_alliance_menu(role: str) -> ReplyKeyboardMarkup:
    buttons = [
        [KeyboardButton(text="🧍 Персонаж"), KeyboardButton(text="🏰 Королевство")],
        [KeyboardButton(text="🧭 Заработок монет"), KeyboardButton(text="🎮 Мини-игры")],
        [KeyboardButton(text="💬 Список чатов")],
    ]
    if role == "owner":
        buttons.append([KeyboardButton(text="💰 Управление монетами")])
    buttons.append([KeyboardButton(text="⬅️ В главное меню")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)

def get_kingdom_keyboard(player) -> InlineKeyboardMarkup:
    sw_lvl = player["sawmill_level"]
    mn_lvl = player["mine_level"]
    fg_lvl = player["forge_level"]
    sw_label = f"🪓 Лесопилка (ур. {sw_lvl})" if sw_lvl > 0 else "🪓 Лесопилка (не построена)"
    mn_label = f"⛏ Шахта (ур. {mn_lvl})" if mn_lvl > 0 else "⛏ Шахта (не построена)"
    fg_label = f"🔥 Кузница (ур. {fg_lvl})" if fg_lvl > 0 else "🔥 Кузница (не построена)"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=sw_label, callback_data="al:sawmill")],
        [InlineKeyboardButton(text=mn_label, callback_data="al:mine")],
        [InlineKeyboardButton(text=fg_label, callback_data="al:forge")],
        [InlineKeyboardButton(text="🛡 Магазин оружия и брони", callback_data="al:shop")],
    ])

def get_expedition_keyboard(status: str) -> InlineKeyboardMarkup:
    if status == "ready":
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🧭 Отправиться в поход (-10 ⚡)", callback_data="al:expedition_start")],
            [InlineKeyboardButton(text="🔄 Обновить статус", callback_data="al:expedition_refresh")],
        ])
    elif status == "in_progress":
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Обновить таймер", callback_data="al:expedition_refresh")],
        ])
    elif status == "finished":
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📜 Узнать итоги похода", callback_data="al:expedition_claim")],
        ])
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Обновить статус", callback_data="al:expedition_refresh")],
    ])

def get_city_event_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚪 Войти в город (рискнуть)", callback_data="al:city_enter")],
        [InlineKeyboardButton(text="🚶 Пройти мимо", callback_data="al:city_pass")],
    ])

def get_owner_coins_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="➕ Дать монеты", callback_data="owner_coins:give"),
            InlineKeyboardButton(text="➖ Забрать монеты", callback_data="owner_coins:take"),
        ]
    ])

def get_minigames_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🪙 Монетка", callback_data="menu:coin"),
            InlineKeyboardButton(text="✂️ КНБ", callback_data="menu:rps"),
        ],
        [
            InlineKeyboardButton(text="❌⭕ Крестики-нолики", callback_data="menu:ttt"),
        ],
        [
            InlineKeyboardButton(text="🏆 Таблицы лидеров", callback_data="lb:menu"),
        ],
    ])

def get_leaderboard_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🪙 Монетка", callback_data="lb:coin"),
            InlineKeyboardButton(text="✂️ КНБ", callback_data="lb:rps"),
        ],
        [
            InlineKeyboardButton(text="❌⭕ Крестики-нолики", callback_data="lb:ttt"),
        ],
        [
            InlineKeyboardButton(text="⬅️ Назад к мини-играм", callback_data="menu:minigames"),
        ],
    ])

def get_leaderboard_keyboard(game_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🪙 Монетка", callback_data="lb:coin"),
            InlineKeyboardButton(text="✂️ КНБ", callback_data="lb:rps"),
        ],
        [
            InlineKeyboardButton(text="❌⭕ Крестики-нолики", callback_data="lb:ttt"),
        ],
        [
            InlineKeyboardButton(text="⬅️ К игре", callback_data=f"menu:{game_key}"),
            InlineKeyboardButton(text="🎮 Мини-игры", callback_data="menu:minigames"),
        ],
    ])

def get_chat_game_info_keyboard(game_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏆 Таблица лидеров", callback_data=f"lb:{game_key}")],
        [InlineKeyboardButton(text="💬 Список чатов", callback_data="show_chats")],
        [InlineKeyboardButton(text="⬅️ Назад к мини-играм", callback_data="menu:minigames")],
    ])

def get_owner_tickets_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="➕ Дать билеты", callback_data="owner_tickets:give"),
            InlineKeyboardButton(text="➖ Забрать билеты", callback_data="owner_tickets:take"),
        ],
        [
            InlineKeyboardButton(text="🎁 Выдать билеты всем", callback_data="owner_tickets:give_all"),
        ],
    ])

def get_ticket_history_owner_keyboard(mode: str) -> InlineKeyboardMarkup:
    if mode == "all":
        btn = InlineKeyboardButton(text="👤 Показать только мои", callback_data="th:my")
    else:
        btn = InlineKeyboardButton(text="📋 Показать все операции", callback_data="th:all")
    return InlineKeyboardMarkup(inline_keyboard=[[btn]])

def get_coin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🦅 Орёл", callback_data="coin:heads"),
            InlineKeyboardButton(text="🪙 Решка", callback_data="coin:tails"),
        ],
        [InlineKeyboardButton(text="🏆 Таблица лидеров", callback_data="lb:coin")],
        [InlineKeyboardButton(text="⬅️ Назад к мини-играм", callback_data="menu:minigames")],
    ])

def get_coin_result_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Сыграть снова", callback_data="menu:coin")],
        [InlineKeyboardButton(text="🏆 Таблица лидеров", callback_data="lb_new:coin")],
        [InlineKeyboardButton(text="⬅️ Назад к мини-играм", callback_data="menu:minigames")],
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

def get_ttt_keyboard(game_id: str, board: list[str]) -> InlineKeyboardMarkup:
    symbols = {"": "⬜️", "X": "❌", "O": "⭕"}
    rows = []
    for r in range(3):
        row_btns = []
        for c in range(3):
            idx = r * 3 + c
            row_btns.append(
                InlineKeyboardButton(
                    text=symbols[board[idx]],
                    callback_data=f"ttt:{game_id}:{idx}",
                )
            )
        rows.append(row_btns)
    rows.append([InlineKeyboardButton(text="❌ Отменить / Сдаться", callback_data=f"ttt_cancel:{game_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def check_ttt_winner(board: list[str]) -> str | None:
    win_lines = [
        (0, 1, 2), (3, 4, 5), (6, 7, 8),
        (0, 3, 6), (1, 4, 7), (2, 5, 8),
        (0, 4, 8), (2, 4, 6),
    ]
    for a, b, c in win_lines:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    if all(cell != "" for cell in board):
        return "draw"
    return None

def parse_pvp_challenge_args(message: Message, cmd_example: str):
    """
    Разбирает цель (reply / @username / text_mention / ID) и ставку (tickets / coins, включая 0 монет).
    Возвращает (target_kind, target_value, currency, bet, error_text).
    """
    coin_words = {"монеты", "монет", "монета", "монетами", "coins", "coin", "м"}
    ticket_words = {"билеты", "билет", "tickets", "ticket", "б"}

    mention_user, cleaned_text = extract_text_mention_user(message)
    raw_text = cleaned_text if cleaned_text is not None else (message.text or "")
    parts = raw_text.strip().split()
    args = parts[1:] if len(parts) > 1 else []

    target_kind = None   # "user_obj" | "username" | "id" | "reply"
    target_value = None
    currency = "tickets"
    bet = 1
    currency_set = False

    if mention_user is not None:
        target_kind = "user_obj"
        target_value = mention_user

    i = 0
    while i < len(args):
        tok = args[i]
        low = tok.lower()

        # Вариант: "монеты 10" или "монеты 0"
        if low in coin_words:
            if currency_set:
                return None, None, None, 0, "❌ Укажите ставку только один раз."
            if i + 1 >= len(args) or not args[i + 1].isdigit() or int(args[i + 1]) < 0:
                return None, None, None, 0, (
                    f"Укажите сумму ставки в монетах (0 — бесплатная игра). Пример:\n"
                    f"<code>{cmd_example} монеты 10</code> или <code>{cmd_example} @username монеты 0</code>"
                )
            currency = "coins"
            bet = int(args[i + 1])
            currency_set = True
            i += 2
            continue

        # Вариант: "10 монет" или "0 монет"
        if tok.isdigit() and i + 1 < len(args) and args[i + 1].lower() in coin_words:
            if currency_set:
                return None, None, None, 0, "❌ Укажите ставку только один раз."
            if int(tok) < 0:
                return None, None, None, 0, "❌ Ставка в монетах должна быть целым неотрицательным числом."
            currency = "coins"
            bet = int(tok)
            currency_set = True
            i += 2
            continue

        # Вариант: "билеты"
        if low in ticket_words:
            if currency_set:
                return None, None, None, 0, "❌ Укажите ставку только один раз."
            currency = "tickets"
            bet = 1
            currency_set = True
            i += 1
            continue

        # Проверяем, является ли токен @юзернеймом, ссылкой t.me или Telegram ID
        id_kind, id_val = parse_user_identifier(tok)
        if id_kind == "username" or (id_kind == "id" and len(tok) >= 5):
            if target_kind is not None:
                return None, None, None, 0, "❌ Укажите только одного соперника."
            target_kind = id_kind
            target_value = id_val
            i += 1
            continue

        return None, None, None, 0, (
            "Неверный формат команды.\n"
            f"• Ответом на сообщение: <code>{cmd_example}</code>, <code>{cmd_example} монеты 10</code> или <code>{cmd_example} монеты 0</code>\n"
            f"• По @юзернейму: <code>{cmd_example} @username</code> или <code>{cmd_example} @username монеты 10</code>\n"
            f"• По ID: <code>{cmd_example} 123456789</code> или <code>{cmd_example} 123456789 монеты 10</code>"
        )

    if target_kind is None:
        if message.reply_to_message and message.reply_to_message.from_user:
            target_kind = "reply"
            target_value = message.reply_to_message.from_user
        else:
            return None, None, None, 0, (
                "Чтобы бросить вызов, ответьте на сообщение игрока или укажите его @юзернейм / ID:\n"
                f"• На 1 билет: <code>{cmd_example}</code> или <code>{cmd_example} @username</code>\n"
                f"• На монеты: <code>{cmd_example} монеты 10</code> или <code>{cmd_example} @username монеты 0</code> (0 — бесплатно)"
            )

    return target_kind, target_value, currency, bet, None

async def resolve_pvp_challenge(message: Message, cmd_example: str):
    """
    Общая проверка соперника, регистрации и баланса для PvP-игр (КНБ и Крестики-нолики).
    Для игры на 0 монет (бесплатной) не требует /start и списания баланса.
    Возвращает словарь {u_challenger, u_opponent, currency, bet, stake_label, is_free} или None.
    """
    target_kind, target_value, currency, bet, err = parse_pvp_challenge_args(message, cmd_example)
    if err:
        await message.reply(err, parse_mode="HTML")
        return None

    is_free = (currency == "coins" and bet == 0)

    challenger = message.from_user
    register_or_update_user(challenger.id, challenger.username, challenger.full_name)
    u_challenger = get_user(challenger.id)

    u_opponent = None
    if target_kind in ("user_obj", "reply"):
        opponent = target_value
        if opponent.is_bot:
            await message.reply("❌ Нельзя вызывать на дуэль бота.")
            return None
        if opponent.id == challenger.id:
            await message.reply("❌ Нельзя играть против самого себя.")
            return None
        register_or_update_user(opponent.id, opponent.username, opponent.full_name)
        u_opponent = get_user(opponent.id)
    elif target_kind == "username":
        u_opponent = find_user_by_identifier(target_value)
        if not u_opponent:
            bot_info = await bot.get_me()
            await message.reply(
                f"❌ Пользователь {html.escape(target_value)} не найден в базе бота.\n"
                f"Попросите его написать /start в боте (https://t.me/{bot_info.username}) "
                f"или отправьте команду ответом на его сообщение.",
                parse_mode="HTML",
            )
            return None
        if u_opponent["user_id"] == challenger.id:
            await message.reply("❌ Нельзя играть против самого себя.")
            return None
    elif target_kind == "id":
        u_opponent = get_user(target_value)
        if not u_opponent:
            bot_info = await bot.get_me()
            await message.reply(
                f"❌ Пользователь с ID <code>{target_value}</code> не найден в базе бота.\n"
                f"Попросите его написать /start в боте (https://t.me/{bot_info.username}) "
                f"или отправьте команду ответом на его сообщение.",
                parse_mode="HTML",
            )
            return None
        if u_opponent["user_id"] == challenger.id:
            await message.reply("❌ Нельзя играть против самого себя.")
            return None

    if is_free:
        stake_label = "0 монет (бесплатная игра)"
    else:
        if not u_challenger or u_challenger["started"] != 1:
            bot_info = await bot.get_me()
            await message.reply(f"❌ Сначала нажмите /start в боте: https://t.me/{bot_info.username}")
            return None
        if not u_opponent or u_opponent["started"] != 1:
            bot_info = await bot.get_me()
            await message.reply(
                f"❌ Игрок {format_display_name(u_opponent)} ещё не нажал /start в боте: https://t.me/{bot_info.username}",
                parse_mode="HTML",
            )
            return None

        if currency == "tickets":
            if u_challenger["tickets"] < bet:
                await message.reply("❌ У вас недостаточно билетов для игры (нужен минимум 1 билет).")
                return None
            if u_opponent["tickets"] < bet:
                await message.reply(
                    f"❌ У игрока {format_display_name(u_opponent)} недостаточно билетов для игры (нужен минимум 1 билет).",
                    parse_mode="HTML",
                )
                return None
            stake_label = "1 билет"
        else:
            p_ch = get_alliance_player(challenger.id)
            p_op = get_alliance_player(u_opponent["user_id"])
            if p_ch["coins"] < bet:
                await message.reply(f"❌ У вас недостаточно монет для ставки ({p_ch['coins']} из {bet}).")
                return None
            if p_op["coins"] < bet:
                await message.reply(
                    f"❌ У игрока {format_display_name(u_opponent)} недостаточно монет для ставки ({p_op['coins']} из {bet}).",
                    parse_mode="HTML",
                )
                return None
            stake_label = f"{bet} монет"

    return {
        "u_challenger": u_challenger,
        "u_opponent": u_opponent,
        "currency": currency,
        "bet": bet,
        "stake_label": stake_label,
        "is_free": is_free,
    }

# ================= ОТСЛЕЖИВАНИЕ ДОБАВЛЕНИЯ В ЧАТЫ =================
@router.my_chat_member()
async def on_bot_chat_member(event: ChatMemberUpdated):
    if event.chat.type in {"group", "supergroup"}:
        if event.new_chat_member.status in {"member", "administrator"}:
            save_group(event.chat.id, event.chat.title, event.chat.username)
        elif event.new_chat_member.status in {"left", "kicked"}:
            remove_group(event.chat.id)

# ================= УПРАВЛЕНИЕ РАССЫЛКОЙ ВЫИГРЫШЕЙ В ЧАТЕ =================
@router.message(F.chat.type.in_({"group", "supergroup"}), Command("win_notify_off"))
async def cmd_win_notify_off(message: Message):
    save_group(message.chat.id, message.chat.title, message.chat.username)
    if not message.from_user:
        return
    if not await can_manage_chat_notifications(message.chat.id, message.from_user.id):
        await message.reply("❌ Эта команда доступна только владельцу бота, администраторам бота и админам этого чата.")
        return
    set_group_win_notify(message.chat.id, False)
    await message.reply(
        "🔕 Рассылка сообщений о выигрыше звёзд в «Монетке» в этом чате <b>отключена</b>.\n"
        "Чтобы включить обратно, введите /win_notify_on",
        parse_mode="HTML",
    )

@router.message(F.chat.type.in_({"group", "supergroup"}), Command("win_notify_on"))
async def cmd_win_notify_on(message: Message):
    save_group(message.chat.id, message.chat.title, message.chat.username)
    if not message.from_user:
        return
    if not await can_manage_chat_notifications(message.chat.id, message.from_user.id):
        await message.reply("❌ Эта команда доступна только владельцу бота, администраторам бота и админам этого чата.")
        return
    set_group_win_notify(message.chat.id, True)
    await message.reply(
        "🔔 Рассылка сообщений о выигрыше звёзд в «Монетке» в этом чате <b>включена</b>.",
        parse_mode="HTML",
    )

# ================= ОБЩИЕ ХЭНДЛЕРЫ =================
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    if message.chat.type != "private":
        save_group(message.chat.id, message.chat.title, message.chat.username)
        bot_info = await bot.get_me()
        await message.reply(
            f"Нажмите /start в личных сообщениях бота: https://t.me/{bot_info.username}"
        )
        return

    await state.clear()
    existing_user = get_user(message.from_user.id)
    is_new_user = existing_user is None or existing_user["started"] == 0

    register_or_update_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
        mark_started=True,
    )

    # Обработка реферальной ссылки: /start ref_<id> или /start <id>
    parts = (message.text or "").strip().split(maxsplit=1)
    if is_new_user and len(parts) > 1:
        payload = parts[1].strip()
        ref_id = 0
        if payload.startswith("ref_") and payload[4:].isdigit():
            ref_id = int(payload[4:])
        elif payload.isdigit():
            ref_id = int(payload)
        if ref_id > 0:
            set_referrer_if_eligible(message.from_user.id, ref_id)

    if not await ensure_subscribed_message(message):
        return

    # Начисляем реферальную награду только после подтверждённой подписки
    await finalize_referral_if_pending(message.from_user.id, message.from_user.username)

    role = get_role(message.from_user.id)

    role_names = {
        "owner": "Владелец",
        "admin": "Администратор",
        "user": "Пользователь",
    }
    await message.answer(
        f"Привет, ваша роль: <b>{role_names[role]}</b>. Выберите действия в меню ниже:\n\n"
        f"Для повторного вызова меню напишите /start. Чтобы узнать команды бота напишите \"альянс\"",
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
        await finalize_referral_if_pending(callback.from_user.id, callback.from_user.username)
        role = get_role(callback.from_user.id)
        role_names = {
            "owner": "Владелец",
            "admin": "Администратор",
            "user": "Пользователь",
        }
        await callback.message.delete()
        await callback.message.answer(
            f"Привет, ваша роль: <b>{role_names[role]}</b>. Выберите действия в меню ниже:\n\n"
            f"Для повторного вызова меню напишите /start. Чтобы узнать команды бота напишите \"альянс\"",
            parse_mode="HTML",
            reply_markup=get_main_menu(role),
        )
        await callback.answer()
    else:
        await callback.answer("❌ Вы ещё не подписаны на канал!", show_alert=True)

@router.message(F.chat.type == "private", F.text == "⬅️ В главное меню")
async def back_to_main_menu(message: Message, state: FSMContext):
    await state.clear()
    if not await ensure_subscribed_message(message):
        return
    role = get_role(message.from_user.id)
    await message.answer(
        "Вы вернулись в главное меню:",
        reply_markup=get_main_menu(role),
    )

# ================= РЕФЕРАЛЬНАЯ СИСТЕМА =================
async def build_referral_text(user_id: int) -> str:
    user = get_user(user_id)
    bot_info = await bot.get_me()
    ref_link = f"https://t.me/{bot_info.username}?start=ref_{user_id}"
    ref_count = user["referral_count"] if user else 0

    lines = [
        "<b>👥 Реферальная система</b>\n",
        "Приглашайте друзей по вашей личной ссылке и получайте бонусы!\n",
        "<b>Награды за каждого приглашённого друга:</b>",
        f"• Вам: <b>+{REFERRAL_REWARD_TICKETS} билет</b> и <b>+{REFERRAL_REWARD_COINS} монет</b>",
        f"• Другу: <b>+{REFERRAL_NEW_USER_COINS} монет</b> бонусом к стартовому балансу\n",
        f"<b>Ваша реферальная ссылка:</b>\n<code>{ref_link}</code>\n",
        f"• Приглашено друзей: <b>{ref_count}</b>",
    ]

    invited = get_invited_users(user_id, limit=10)
    if invited:
        lines.append("\n<b>Последние приглашённые:</b>")
        for r in invited:
            lines.append(f"• {format_display_name(r)}")

    return "\n".join(lines)

def build_referral_top_text() -> str:
    rows = get_referral_leaderboard(limit=10)
    if not rows:
        return "<b>🏆 Топ рефоводов</b>\n\nПока никто не пригласил друзей."
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = ["<b>🏆 Топ рефоводов (топ 10):</b>\n"]
    for idx, r in enumerate(rows, start=1):
        prefix = medals.get(idx, f"{idx}.")
        name = format_display_name(r)
        lines.append(f"{prefix} {name} — приглашено: <b>{r['referral_count']}</b>")
    return "\n".join(lines)

@router.message(F.chat.type == "private", F.text == "👥 Рефералы")
async def show_referrals(message: Message):
    if not await ensure_subscribed_message(message):
        return
    register_or_update_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
        mark_started=True,
    )
    text = await build_referral_text(message.from_user.id)
    await message.answer(
        text,
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=get_referral_keyboard(),
    )

@router.callback_query(F.data == "ref:menu")
async def cb_ref_menu(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text = await build_referral_text(callback.from_user.id)
    try:
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=get_referral_keyboard(),
        )
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data == "ref:top")
async def cb_ref_top(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text = build_referral_top_text()
    try:
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=get_referral_top_keyboard(),
        )
    except Exception:
        pass
    await callback.answer()

# ================= ИГРА «АЛЬЯНС» =================
@router.message(F.chat.type == "private", F.text == "⚔️ Альянс")
async def open_alliance_menu(message: Message, state: FSMContext):
    await state.clear()
    if not await ensure_subscribed_message(message):
        return
    register_or_update_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
        mark_started=True,
    )
    ensure_alliance_player(message.from_user.id)
    role = get_role(message.from_user.id)
    await message.answer(
        "⚔️ <b>Добро пожаловать в игру «Альянс»!</b>\n\n"
        "Развивайте своё королевство, отправляйтесь в походы за монетами, "
        "улучшайте шахты и лесопилки, покупайте мощное оружие и броню!\n\n"
        "Выберите действие в меню ниже:",
        parse_mode="HTML",
        reply_markup=get_alliance_menu(role),
    )

@router.message(F.chat.type == "private", F.text == "🧍 Персонаж")
async def show_alliance_character(message: Message):
    if not await ensure_subscribed_message(message):
        return
    register_or_update_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
        mark_started=True,
    )
    player = get_alliance_player(message.from_user.id)
    eq_a = player["equipped_armor"] or ""
    if eq_a in ARMORS:
        armor_str = f"{ARMORS[eq_a]['emoji']} {ARMORS[eq_a]['name']} (+{ARMORS[eq_a]['defense']} защ.)"
    else:
        armor_str = "Нет"

    eq_w = player["equipped_weapon"] or ""
    if eq_w in WEAPONS:
        weapon_str = f"{WEAPONS[eq_w]['emoji']} {WEAPONS[eq_w]['name']} (+{WEAPONS[eq_w]['damage']} ур.)"
    else:
        weapon_str = "Кулаки (+0)"

    total_def = get_total_defense(player)
    total_dmg = get_total_damage(player)

    text = (
        "<b>🧍 Профиль персонажа «Альянс»</b>\n\n"
        "<b>Характеристики:</b>\n"
        f"• ⚡ Энергия: <b>{player['energy']} / {player['max_energy']}</b> "
        f"<i>(10 ⚡ восстанавливаются 20 мин)</i>\n"
        f"• ❤️ Здоровье: <b>{player['hp']} / {player['max_hp']}</b>\n"
        f"• ⚔️ Урон: <b>{total_dmg}</b> (оружие: {weapon_str})\n"
        f"• 🛡 Защита: <b>{total_def}</b> (броня: {armor_str})\n\n"
        "<b>Ресурсы и валюта:</b>\n"
        f"• 🪙 Монеты: <b>{player['coins']}</b>\n"
        f"• 🪵 Дерево: <b>{player['wood']}</b>\n"
        f"• 🧱 Камень: <b>{player['stone']}</b>\n"
        f"• 🪨 Уголь: <b>{player['coal']}</b>\n"
        f"• ⛓ Железо: <b>{player['iron']}</b>\n"
        f"• 🔩 Сталь: <b>{player['steel']}</b>\n"
        f"• 💎 Алмазы: <b>{player['diamonds']}</b>"
    )
    await message.answer(text, parse_mode="HTML")

# --- ЗАРАБОТОК МОНЕТ (ПОХОД) ---
def build_expedition_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    player = get_alliance_player(user_id)
    now_ts = int(time.time())
    end_ts = player["expedition_end_ts"]
    pending = player["expedition_pending_event"] or ""

    if pending == "abandoned_city":
        text = (
            "<b>🏰 Итог похода: Заброшенный город!</b>\n\n"
            "Во время экспедиции ваш отряд наткнулся на древний заброшенный город.\n"
            "Вы можете рискнуть и войти внутрь:\n"
            "• Найти сокровищницу: <b>от 10 до 50 монет</b> 💰\n"
            "• Либо попасть в ловушку: <b>потеря от 0 до 15 монет</b> ⚠️\n\n"
            "Или можно пройти мимо и вернуться без лишнего риска."
        )
        return text, get_city_event_keyboard()

    if end_ts > 0 and now_ts >= end_ts:
        text = (
            "<b>🧭 Поход завершён!</b>\n\n"
            "Ваш персонаж вернулся из экспедиции.\n"
            "Нажмите кнопку ниже, чтобы узнать результаты похода!"
        )
        return text, get_expedition_keyboard("finished")

    if end_ts > 0:
        left = end_ts - now_ts
        text = (
            "<b>🧭 Персонаж находится в походе...</b>\n\n"
            f"⏳ До возвращения отряда осталось: <b>{format_duration(left)}</b>.\n\n"
            "По истечении 5 минут будет определён случайный исход похода."
        )
        return text, get_expedition_keyboard("in_progress")

    text = (
        "<b>🧭 Заработок монет — Поход</b>\n\n"
        "Отправьтесь в поход, чтобы заработать внутриигровые монеты!\n\n"
        "<b>Условия похода:</b>\n"
        f"• Расход энергии: <b>{EXPEDITION_ENERGY_COST} ⚡</b> (у вас: <b>{player['energy']} / {player['max_energy']}</b>)\n"
        "• Время похода: <b>5 минут</b>\n"
        "• Восстановление энергии: <b>10 ⚡ восстанавливаются за 20 минут</b>\n\n"
        "<b>Возможные исходы похода:</b>\n"
        "• 👺 Убит гоблин — <b>+2–5 монет</b>\n"
        "• 📦 Найдено сокровище — <b>+5–25 монет</b>\n"
        "• 🛡 Помощь в защите деревни — <b>+5–10 монет</b>\n"
        "• 🏰 Находка заброшенного города (функциональный интерактивный ивент с выбором!)\n\n"
        "Готовы отправиться в путь?"
    )
    return text, get_expedition_keyboard("ready")

@router.message(F.chat.type == "private", F.text.in_({"🧭 Заработок монет", "Заработок монет", "Поход", "🧭 Поход"}))
async def show_expedition_screen(message: Message):
    if not await ensure_subscribed_message(message):
        return
    text, kb = build_expedition_view(message.from_user.id)
    await message.answer(text, parse_mode="HTML", reply_markup=kb)

@router.callback_query(F.data == "al:expedition_refresh")
async def cb_expedition_refresh(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text, kb = build_expedition_view(callback.from_user.id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data == "al:expedition_start")
async def cb_expedition_start(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(user_id)
    if player["expedition_end_ts"] > 0:
        await callback.answer("Вы уже находитесь в походе!", show_alert=True)
        return
    if player["expedition_pending_event"]:
        await callback.answer("Сначала завершите текущее событие похода!", show_alert=True)
        return

    if player["energy"] < EXPEDITION_ENERGY_COST:
        await callback.answer(
            f"❌ Недостаточно энергии! Нужно {EXPEDITION_ENERGY_COST} ⚡ (у вас {player['energy']} ⚡).\n"
            f"Энергия восстанавливается: 10 ⚡ за 20 минут.",
            show_alert=True,
        )
        return

    now_ts = int(time.time())
    end_ts = now_ts + EXPEDITION_DURATION_SECONDS
    new_energy = player["energy"] - EXPEDITION_ENERGY_COST

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            UPDATE alliance_players
            SET energy = ?, expedition_end_ts = ?, expedition_pending_event = ''
            WHERE user_id = ?
            """,
            (new_energy, end_ts, user_id),
        )
        conn.commit()

    await callback.answer("🧭 Вы отправились в поход! Результат через 5 минут.", show_alert=True)
    text, kb = build_expedition_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

@router.callback_query(F.data == "al:expedition_claim")
async def cb_expedition_claim(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(user_id)
    now_ts = int(time.time())
    if player["expedition_end_ts"] <= 0 or now_ts < player["expedition_end_ts"]:
        await callback.answer("Поход ещё не завершён!", show_alert=True)
        return

    # 35% гоблин, 25% сокровище, 25% защита деревни, 15% заброшенный город
    roll = random.random() * 100
    if roll < 35:
        coins_gain = random.randint(2, 5)
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                "UPDATE alliance_players SET expedition_end_ts = 0, expedition_pending_event = '' WHERE user_id = ?",
                (user_id,),
            )
            conn.commit()
        add_coins(user_id, coins_gain, reason="Поход: убит гоблин")
        p_now = get_alliance_player(user_id)
        text = (
            "<b>👺 Итоги похода: Убит гоблин!</b>\n\n"
            "На лесной тропе ваш отряд столкнулся с гоблином-разбойником и успешно одолел его!\n"
            f"• Награда: <b>+{coins_gain} монет</b>\n"
            f"• Ваш баланс: <b>{p_now['coins']} монет</b>"
        )
        kb = get_expedition_keyboard("ready")
    elif roll < 60:
        coins_gain = random.randint(5, 25)
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                "UPDATE alliance_players SET expedition_end_ts = 0, expedition_pending_event = '' WHERE user_id = ?",
                (user_id,),
            )
            conn.commit()
        add_coins(user_id, coins_gain, reason="Поход: найдено сокровище")
        p_now = get_alliance_player(user_id)
        text = (
            "<b>📦 Итоги похода: Найдено сокровище!</b>\n\n"
            "В тайнике под корнями векового дуба вы обнаружили сундук с древними монетами!\n"
            f"• Награда: <b>+{coins_gain} монет</b>\n"
            f"• Ваш баланс: <b>{p_now['coins']} монет</b>"
        )
        kb = get_expedition_keyboard("ready")
    elif roll < 85:
        coins_gain = random.randint(5, 10)
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                "UPDATE alliance_players SET expedition_end_ts = 0, expedition_pending_event = '' WHERE user_id = ?",
                (user_id,),
            )
            conn.commit()
        add_coins(user_id, coins_gain, reason="Поход: защита деревни")
        p_now = get_alliance_player(user_id)
        text = (
            "<b>🛡 Итоги похода: Помощь в защите деревни!</b>\n\n"
            "Вы помогли местным жителям отразить набег диких зверей. В благодарность старейшина щедро наградил вас.\n"
            f"• Награда: <b>+{coins_gain} монет</b>\n"
            f"• Ваш баланс: <b>{p_now['coins']} монет</b>"
        )
        kb = get_expedition_keyboard("ready")
    else:
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                "UPDATE alliance_players SET expedition_end_ts = 0, expedition_pending_event = 'abandoned_city' WHERE user_id = ?",
                (user_id,),
            )
            conn.commit()
        text = (
            "<b>🏰 Особое событие: Заброшенный город!</b>\n\n"
            "В тумане показались руины забытого города. Здесь можно сорвать куш или угодить в ловушку:\n"
            "• Найти казну: <b>от 10 до 50 монет</b> 💰\n"
            "• Наткнуться на ловушку: <b>потеря от 0 до 15 монет</b> ⚠️\n\n"
            "Что решите сделать?"
        )
        kb = get_city_event_keyboard()

    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data == "al:city_enter")
async def cb_city_enter(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(user_id)
    if player["expedition_pending_event"] != "abandoned_city":
        await callback.answer("Событие уже завершено.", show_alert=True)
        return

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE alliance_players SET expedition_pending_event = '' WHERE user_id = ?", (user_id,))
        conn.commit()

    if random.random() < 0.5:
        gain = random.randint(10, 50)
        add_coins(user_id, gain, reason="Заброшенный город: сокровище")
        p_now = get_alliance_player(user_id)
        text = (
            "<b>🎉 Успех в Заброшенном городе!</b>\n\n"
            "Вы аккуратно обошли старые механизмы и нашли тайную казну правителя!\n"
            f"• Получено: <b>+{gain} монет</b>\n"
            f"• Баланс монет: <b>{p_now['coins']}</b>"
        )
    else:
        loss = random.randint(0, 15)
        add_coins(user_id, -loss, reason="Заброшенный город: ловушка")
        p_now = get_alliance_player(user_id)
        if loss > 0:
            text = (
                "<b>💥 Ловушка в Заброшенном городе!</b>\n\n"
                "Под вашей ногой щёлкнула плита, и часть золота высыпалась в глубокую расщелину!\n"
                f"• Потеряно: <b>-{loss} монет</b>\n"
                f"• Баланс монет: <b>{p_now['coins']}</b>"
            )
        else:
            text = (
                "<b>💨 Ловушка сработала, но вы увернулись!</b>\n\n"
                "Стрелы пролетели в сантиметре от вас. Вы не потеряли монет, но и сокровищ не нашли.\n"
                f"• Баланс монет: <b>{p_now['coins']}</b>"
            )

    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=get_expedition_keyboard("ready"))
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data == "al:city_pass")
async def cb_city_pass(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(user_id)
    if player["expedition_pending_event"] != "abandoned_city":
        await callback.answer("Событие уже завершено.", show_alert=True)
        return

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE alliance_players SET expedition_pending_event = '' WHERE user_id = ?", (user_id,))
        conn.commit()

    text = (
        "<b>🚶 Вы прошли мимо заброшенного города</b>\n\n"
        "Вы решили не рисковать отрядом и благополучно вернулись в лагерь. "
        "Ваши ресурсы и монеты остались в полной сохранности!"
    )
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=get_expedition_keyboard("ready"))
    except Exception:
        pass
    await callback.answer()

# --- КОРОЛЕВСТВО ---
def build_kingdom_view(player) -> tuple[str, InlineKeyboardMarkup]:
    sw_lvl = player["sawmill_level"]
    mn_lvl = player["mine_level"]
    fg_lvl = player["forge_level"]

    sw_info = f"ур. {sw_lvl}/{MAX_BUILDING_LEVEL} ({get_sawmill_yield(sw_lvl)} дер. / 5 мин)" if sw_lvl > 0 else "не построена"
    mn_info = f"ур. {mn_lvl}/{MAX_BUILDING_LEVEL} (множитель x{get_mine_mult(mn_lvl)})" if mn_lvl > 0 else "не построена"
    if fg_lvl > 0:
        lo, hi = get_forge_output_range(fg_lvl)
        fg_info = f"ур. {fg_lvl}/{MAX_BUILDING_LEVEL} ({lo}-{hi} стали / 5 мин)"
    else:
        fg_info = "не построена"

    text = (
        "<b>🏰 Ваше королевство</b>\n\n"
        f"• 🪓 <b>Лесопилка</b> — {sw_info}\n"
        f"• ⛏ <b>Шахта</b> — {mn_info}\n"
        f"• 🔥 <b>Кузница</b> — {fg_info}\n\n"
        "<b>Баланс ресурсов:</b>\n"
        f"🪙 {player['coins']} | 🪵 {player['wood']} | 🧱 {player['stone']} | "
        f"🪨 {player['coal']} | ⛓ {player['iron']} | 🔩 {player['steel']} | 💎 {player['diamonds']}\n\n"
        "Выберите здание или магазин:"
    )
    return text, get_kingdom_keyboard(player)

@router.message(F.chat.type == "private", F.text == "🏰 Королевство")
async def show_kingdom(message: Message):
    if not await ensure_subscribed_message(message):
        return
    player = get_alliance_player(message.from_user.id)
    text, kb = build_kingdom_view(player)
    await message.answer(text, parse_mode="HTML", reply_markup=kb)

@router.callback_query(F.data == "al:kingdom")
async def cb_kingdom(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(callback.from_user.id)
    text, kb = build_kingdom_view(player)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass
    await callback.answer()

# --- ЛЕСОПИЛКА ---
def build_sawmill_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    player = get_alliance_player(user_id)
    lvl = player["sawmill_level"]
    rows = []

    if lvl == 0:
        cost = get_sawmill_cost(1)
        text = (
            "<b>🪓 Лесопилка</b> (не построена)\n\n"
            "Работает автоматически и добывает дерево каждые 5 минут.\n"
            f"• Скорость на 1 уровне: <b>1 дерево / 5 мин</b>\n"
            f"• Цена постройки (ур. 1): <b>{format_cost(cost)}</b>\n"
            f"• Ваши монеты: <b>{player['coins']}</b>\n\n"
            "Каждый следующий уровень увеличивает стоимость и добычу на 100% (×2)."
        )
        rows.append([InlineKeyboardButton(text=f"🔨 Построить ({format_cost(cost)})", callback_data="al:sawmill_upgrade")])
    else:
        rate = get_sawmill_yield(lvl)
        now_ts = int(time.time())
        last_ts = player["sawmill_last_collect"] or now_ts
        elapsed = max(0, now_ts - last_ts)
        cycles = elapsed // SAWMILL_CYCLE_SECONDS
        ready_wood = cycles * rate
        next_in = SAWMILL_CYCLE_SECONDS - (elapsed % SAWMILL_CYCLE_SECONDS)

        text = (
            f"<b>🪓 Лесопилка</b> (ур. {lvl}/{MAX_BUILDING_LEVEL})\n\n"
            f"• Добыча: <b>{rate} дер. / 5 мин</b>\n"
            f"• Готово к сбору: <b>{ready_wood} дер.</b>\n"
            f"• Следующее дерево через: <b>{format_duration(next_in)}</b>\n"
            f"• Ваши ресурсы: 🪙 {player['coins']} | 🪵 {player['wood']}"
        )
        if ready_wood > 0:
            rows.append([InlineKeyboardButton(text=f"🪵 Собрать дерево (+{ready_wood})", callback_data="al:sawmill_collect")])
        else:
            rows.append([InlineKeyboardButton(text="🔄 Обновить", callback_data="al:sawmill")])

        if lvl < MAX_BUILDING_LEVEL:
            cost = get_sawmill_cost(lvl + 1)
            text += (
                f"\n\n<b>Улучшение до ур. {lvl + 1}:</b>\n"
                f"• Добыча станет: <b>{get_sawmill_yield(lvl + 1)} дер. / 5 мин</b>\n"
                f"• Стоимость: <b>{format_cost(cost)}</b>"
            )
            rows.append([InlineKeyboardButton(text=f"⬆️ Улучшить ({format_cost(cost)})", callback_data="al:sawmill_upgrade")])
        else:
            text += "\n\n✅ Достигнут максимальный уровень (10)!"

    rows.append([InlineKeyboardButton(text="⬅️ Назад в королевство", callback_data="al:kingdom")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)

@router.callback_query(F.data == "al:sawmill")
async def cb_sawmill(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text, kb = build_sawmill_view(callback.from_user.id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data == "al:sawmill_collect")
async def cb_sawmill_collect(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    gain, _ = collect_sawmill_if_ready(callback.from_user.id)
    if gain > 0:
        await callback.answer(f"🪵 Собрано +{gain} дерева!", show_alert=True)
    else:
        await callback.answer("Пока нечего собирать, подождите.", show_alert=True)
    text, kb = build_sawmill_view(callback.from_user.id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

@router.callback_query(F.data == "al:sawmill_upgrade")
async def cb_sawmill_upgrade(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(user_id)
    lvl = player["sawmill_level"]
    if lvl >= MAX_BUILDING_LEVEL:
        await callback.answer("Достигнут максимальный уровень!", show_alert=True)
        return

    collected = 0
    if lvl > 0:
        collected, _ = collect_sawmill_if_ready(user_id)

    target_lvl = lvl + 1
    cost = get_sawmill_cost(target_lvl)
    deduct = {k: -v for k, v in cost.items()}
    reason = f"Постройка лесопилки ур. {target_lvl}" if lvl == 0 else f"Улучшение лесопилки до ур. {target_lvl}"
    if not modify_resources(user_id, deduct, reason=reason):
        await callback.answer(f"❌ Недостаточно ресурсов! Нужно: {format_cost(cost)}.", show_alert=True)
        return

    now_ts = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        if lvl == 0:
            conn.execute(
                "UPDATE alliance_players SET sawmill_level = ?, sawmill_last_collect = ? WHERE user_id = ?",
                (target_lvl, now_ts, user_id),
            )
        else:
            conn.execute(
                "UPDATE alliance_players SET sawmill_level = ? WHERE user_id = ?",
                (target_lvl, user_id),
            )
        conn.commit()

    extra = f" (автосбор: +{collected} дер.)" if collected > 0 else ""
    await callback.answer(f"✅ Лесопилка улучшена до ур. {target_lvl}!{extra}", show_alert=True)
    text, kb = build_sawmill_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

# --- ШАХТА ---
def build_mine_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    player = get_alliance_player(user_id)
    lvl = player["mine_level"]
    rows = []

    if lvl == 0:
        cost = get_mine_cost(1)
        text = (
            "<b>⛏ Шахта</b> (не построена)\n\n"
            "В шахту можно спускаться раз в 15 минут.\n"
            "<b>Возможная добыча (ур. 1):</b>\n"
            "• 🪨 Уголь (3–10 шт.) — 35%\n"
            "• 🧱 Камень (3–10 шт.) — 35%\n"
            "• ⛓ Железо (2–5 шт.) — 20%\n"
            "• 💎 Алмаз (1 шт.) — 10%\n\n"
            "С <b>3 уровня</b> можно добывать выбранный ресурс, но шанс снижается в 2 раза.\n"
            f"• Цена постройки (ур. 1): <b>{format_cost(cost)}</b>\n"
            f"• Ваши ресурсы: 🪙 {player['coins']} | 🪵 {player['wood']}"
        )
        rows.append([InlineKeyboardButton(text=f"🔨 Построить ({format_cost(cost)})", callback_data="al:mine_upgrade")])
    else:
        mult = get_mine_mult(lvl)
        now_ts = int(time.time())
        remaining = max(0, MINE_COOLDOWN_SECONDS - (now_ts - player["mine_last_use"]))

        text = (
            f"<b>⛏ Шахта</b> (ур. {lvl}/{MAX_BUILDING_LEVEL}, множитель ×{mult})\n\n"
            "<b>Случайная добыча:</b>\n"
            f"• 🪨 Уголь ({3*mult}–{10*mult} шт.) — 35%\n"
            f"• 🧱 Камень ({3*mult}–{10*mult} шт.) — 35%\n"
            f"• ⛓ Железо ({2*mult}–{5*mult} шт.) — 20%\n"
            f"• 💎 Алмаз ({1*mult} шт.) — 10%\n\n"
        )
        if remaining > 0:
            text += f"⏳ Следующий спуск доступен через: <b>{format_duration(remaining)}</b>\n"
            rows.append([InlineKeyboardButton(text="🔄 Обновить таймер", callback_data="al:mine")])
        else:
            text += "✅ <b>Можно спуститься в шахту!</b>\n"
            rows.append([InlineKeyboardButton(text="⛏ Спуститься (случайный ресурс)", callback_data="al:mine_dig:random")])
            if lvl >= 3:
                text += "\n<b>Выбор ресурса (с ур. 3, шанс ÷2):</b>"
                rows.append([
                    InlineKeyboardButton(text="🪨 Уголь (17.5%)", callback_data="al:mine_dig:coal"),
                    InlineKeyboardButton(text="🧱 Камень (17.5%)", callback_data="al:mine_dig:stone"),
                ])
                rows.append([
                    InlineKeyboardButton(text="⛓ Железо (10%)", callback_data="al:mine_dig:iron"),
                    InlineKeyboardButton(text="💎 Алмаз (5%)", callback_data="al:mine_dig:diamonds"),
                ])
            else:
                text += "\n🔒 Целевая добыча выбранного ресурса откроется на <b>3 уровне</b>."

        if lvl < MAX_BUILDING_LEVEL:
            cost = get_mine_cost(lvl + 1)
            text += (
                f"\n\n<b>Улучшение до ур. {lvl + 1}:</b>\n"
                f"• Множитель добычи станет: <b>×{get_mine_mult(lvl + 1)}</b>\n"
                f"• Стоимость: <b>{format_cost(cost)}</b>"
            )
            rows.append([InlineKeyboardButton(text=f"⬆️ Улучшить ({format_cost(cost)})", callback_data="al:mine_upgrade")])
        else:
            text += "\n\n✅ Достигнут максимальный уровень (10)!"

    rows.append([InlineKeyboardButton(text="⬅️ Назад в королевство", callback_data="al:kingdom")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)

@router.callback_query(F.data == "al:mine")
async def cb_mine(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text, kb = build_mine_view(callback.from_user.id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data.startswith("al:mine_dig:"))
async def cb_mine_dig(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    mode = callback.data.split(":")[2]
    player = get_alliance_player(user_id)
    lvl = player["mine_level"]
    if lvl <= 0:
        await callback.answer("Сначала постройте шахту!", show_alert=True)
        return

    now_ts = int(time.time())
    remaining = max(0, MINE_COOLDOWN_SECONDS - (now_ts - player["mine_last_use"]))
    if remaining > 0:
        await callback.answer(f"⏳ Шахта на перезарядке! Осталось: {format_duration(remaining)}", show_alert=True)
        return

    if mode != "random":
        if lvl < 3:
            await callback.answer("Целевая добыча открывается с 3 уровня шахты!", show_alert=True)
            return
        if mode not in MINE_RESOURCES:
            await callback.answer("Неверный ресурс.", show_alert=True)
            return

    mult = get_mine_mult(lvl)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE alliance_players SET mine_last_use = ? WHERE user_id = ?", (now_ts, user_id))
        conn.commit()

    if mode == "random":
        r = random.random() * 100
        if r < 35:
            res_key = "coal"
        elif r < 70:
            res_key = "stone"
        elif r < 90:
            res_key = "iron"
        else:
            res_key = "diamonds"
        info = MINE_RESOURCES[res_key]
        amount = random.randint(info["min"], info["max"]) * mult
        modify_resources(user_id, {res_key: amount})
        result_msg = f"⛏ Вы добыли: {info['emoji']} {info['name']} — +{amount} шт.!"
    else:
        info = MINE_RESOURCES[mode]
        chance = info["chance"] / 2.0
        if random.random() * 100 < chance:
            amount = random.randint(info["min"], info["max"]) * mult
            modify_resources(user_id, {mode: amount})
            result_msg = f"🎉 Удача ({chance}%): {info['emoji']} {info['name']} — +{amount} шт.!"
        else:
            result_msg = f"😔 Неудача! Ресурс «{info['name']}» не найден (шанс был {chance}%)."

    await callback.answer(result_msg, show_alert=True)
    text, kb = build_mine_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

@router.callback_query(F.data == "al:mine_upgrade")
async def cb_mine_upgrade(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(user_id)
    lvl = player["mine_level"]
    if lvl >= MAX_BUILDING_LEVEL:
        await callback.answer("Достигнут максимальный уровень!", show_alert=True)
        return

    target_lvl = lvl + 1
    cost = get_mine_cost(target_lvl)
    deduct = {k: -v for k, v in cost.items()}
    reason = f"Постройка шахты ур. {target_lvl}" if lvl == 0 else f"Улучшение шахты до ур. {target_lvl}"
    if not modify_resources(user_id, deduct, reason=reason):
        await callback.answer(f"❌ Недостаточно ресурсов! Нужно: {format_cost(cost)}.", show_alert=True)
        return

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE alliance_players SET mine_level = ? WHERE user_id = ?", (target_lvl, user_id))
        conn.commit()

    await callback.answer(f"✅ Шахта улучшена до ур. {target_lvl}!", show_alert=True)
    text, kb = build_mine_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

# --- КУЗНИЦА ---
def build_forge_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    player = get_alliance_player(user_id)
    lvl = player["forge_level"]
    rows = []

    if lvl == 0:
        cost = get_forge_cost(1)
        text = (
            "<b>🔥 Кузница</b> (не построена)\n\n"
            "Переплавляет уголь и железо в сталь за 5 минут.\n"
            "• На 1 уровне: <b>6 угля + 3 железа → 1–2 стали</b>\n"
            f"• Цена постройки (ур. 1): <b>{format_cost(cost)}</b>\n"
            f"• Ваши ресурсы: 🪙 {player['coins']} | 🪵 {player['wood']} | 🪨 {player['coal']}"
        )
        rows.append([InlineKeyboardButton(text=f"🔨 Построить ({format_cost(cost)})", callback_data="al:forge_upgrade")])
    else:
        inputs = get_forge_inputs(lvl)
        lo, hi = get_forge_output_range(lvl)
        now_ts = int(time.time())
        end_ts = player["forge_end_ts"]
        pending = player["forge_pending_steel"]

        text = (
            f"<b>🔥 Кузница</b> (ур. {lvl}/{MAX_BUILDING_LEVEL})\n\n"
            f"• Рецепт плавки: <b>{inputs['coal']} угля + {inputs['iron']} железа → {lo}–{hi} стали</b> (5 мин)\n"
            f"• Ваши ресурсы: 🪙 {player['coins']} | 🪵 {player['wood']} | 🪨 {player['coal']} | "
            f"⛓ {player['iron']} | 🔩 {player['steel']}\n\n"
        )
        if end_ts > 0 and now_ts >= end_ts:
            text += f"✅ <b>Плавка завершена!</b> Готово к получению: <b>{pending} стали</b>."
            rows.append([InlineKeyboardButton(text=f"🔩 Забрать сталь (+{pending})", callback_data="al:forge_collect")])
        elif end_ts > 0:
            left = end_ts - now_ts
            text += f"⏳ Идёт плавка... Осталось: <b>{format_duration(left)}</b>."
            rows.append([InlineKeyboardButton(text="🔄 Обновить таймер", callback_data="al:forge")])
        else:
            text += "Кузница свободна и готова к плавке."
            rows.append([InlineKeyboardButton(text="🔥 Начать плавку", callback_data="al:forge_smelt")])

        if lvl < MAX_BUILDING_LEVEL:
            cost = get_forge_cost(lvl + 1)
            n_in = get_forge_inputs(lvl + 1)
            n_lo, n_hi = get_forge_output_range(lvl + 1)
            text += (
                f"\n\n<b>Улучшение до ур. {lvl + 1}:</b>\n"
                f"• Вместимость: <b>{n_in['coal']} угля + {n_in['iron']} железа → {n_lo}–{n_hi} стали</b>\n"
                f"• Стоимость: <b>{format_cost(cost)}</b>"
            )
            rows.append([InlineKeyboardButton(text=f"⬆️ Улучшить ({format_cost(cost)})", callback_data="al:forge_upgrade")])
        else:
            text += "\n\n✅ Достигнут максимальный уровень (10)!"

    rows.append([InlineKeyboardButton(text="⬅️ Назад в королевство", callback_data="al:kingdom")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)

@router.callback_query(F.data == "al:forge")
async def cb_forge(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text, kb = build_forge_view(callback.from_user.id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data == "al:forge_smelt")
async def cb_forge_smelt(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(user_id)
    lvl = player["forge_level"]
    if lvl <= 0:
        await callback.answer("Сначала постройте кузницу!", show_alert=True)
        return
    if player["forge_end_ts"] > 0:
        await callback.answer("Кузница уже занята плавкой!", show_alert=True)
        return

    inputs = get_forge_inputs(lvl)
    deduct = {"coal": -inputs["coal"], "iron": -inputs["iron"]}
    if not modify_resources(user_id, deduct):
        await callback.answer(
            f"❌ Недостаточно ресурсов! Нужно: {format_cost(inputs)}.",
            show_alert=True,
        )
        return

    lo, hi = get_forge_output_range(lvl)
    steel_out = random.randint(lo, hi)
    end_ts = int(time.time()) + FORGE_SMELT_SECONDS
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "UPDATE alliance_players SET forge_end_ts = ?, forge_pending_steel = ? WHERE user_id = ?",
            (end_ts, steel_out, user_id),
        )
        conn.commit()

    await callback.answer("🔥 Плавка началась! Забрать сталь можно через 5 минут.", show_alert=True)
    text, kb = build_forge_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

@router.callback_query(F.data == "al:forge_collect")
async def cb_forge_collect(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(user_id)
    now_ts = int(time.time())
    if player["forge_end_ts"] <= 0 or now_ts < player["forge_end_ts"]:
        await callback.answer("Сталь ещё не готова!", show_alert=True)
        return

    gain = player["forge_pending_steel"]
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "UPDATE alliance_players SET steel = steel + ?, forge_end_ts = 0, forge_pending_steel = 0 WHERE user_id = ?",
            (gain, user_id),
        )
        conn.commit()

    await callback.answer(f"🔩 Получено +{gain} стали!", show_alert=True)
    text, kb = build_forge_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

@router.callback_query(F.data == "al:forge_upgrade")
async def cb_forge_upgrade(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    player = get_alliance_player(user_id)
    lvl = player["forge_level"]
    if lvl >= MAX_BUILDING_LEVEL:
        await callback.answer("Достигнут максимальный уровень!", show_alert=True)
        return
    if player["forge_end_ts"] > 0:
        await callback.answer("Дождитесь окончания текущей плавки и заберите сталь!", show_alert=True)
        return

    target_lvl = lvl + 1
    cost = get_forge_cost(target_lvl)
    deduct = {k: -v for k, v in cost.items()}
    reason = f"Постройка кузницы ур. {target_lvl}" if lvl == 0 else f"Улучшение кузницы до ур. {target_lvl}"
    if not modify_resources(user_id, deduct, reason=reason):
        await callback.answer(f"❌ Недостаточно ресурсов! Нужно: {format_cost(cost)}.", show_alert=True)
        return

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE alliance_players SET forge_level = ? WHERE user_id = ?", (target_lvl, user_id))
        conn.commit()

    await callback.answer(f"✅ Кузница улучшена до ур. {target_lvl}!", show_alert=True)
    text, kb = build_forge_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

# --- МАГАЗИН ОРУЖИЯ И БРОНИ ---
def build_shop_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    player = get_alliance_player(user_id)
    owned_a = get_owned_armors(player)
    eq_a = player["equipped_armor"] or ""
    owned_w = get_owned_weapons(player)
    eq_w = player["equipped_weapon"] or ""

    lines = [
        "<b>🛡 Магазин оружия и брони</b>\n",
        f"Ваши ресурсы: 🪙 {player['coins']} | 🪵 {player['wood']} | 🔩 {player['steel']} | 💎 {player['diamonds']}\n",
        "<b>🛡 Броня:</b>",
    ]
    rows = []
    for key, data in ARMORS.items():
        status = ""
        if key == eq_a:
            status = " (надета ✅)"
        elif key in owned_a:
            status = " (куплена)"
        lines.append(
            f"• {data['emoji']} <b>{data['name']}</b> — +{data['defense']} к защите{status}\n"
            f"  Цена: {format_cost(data['cost'])}"
        )
        if key == eq_a:
            rows.append([InlineKeyboardButton(text=f"✅ {data['name']} (надета)", callback_data=f"al:armor_eq:{key}")])
        elif key in owned_a:
            rows.append([InlineKeyboardButton(text=f"👕 Надеть: {data['name']}", callback_data=f"al:armor_eq:{key}")])
        else:
            rows.append([InlineKeyboardButton(text=f"🛒 Купить: {data['name']}", callback_data=f"al:armor_buy:{key}")])

    lines.append("\n<b>⚔️ Оружие:</b>")
    for key, data in WEAPONS.items():
        status = ""
        if key == eq_w:
            status = " (экипировано ✅)"
        elif key in owned_w:
            status = " (куплено)"
        lines.append(
            f"• {data['emoji']} <b>{data['name']}</b> — +{data['damage']} к урону{status}\n"
            f"  Цена: {format_cost(data['cost'])}"
        )
        if key == eq_w:
            rows.append([InlineKeyboardButton(text=f"✅ {data['name']} (экипировано)", callback_data=f"al:weapon_eq:{key}")])
        elif key in owned_w:
            rows.append([InlineKeyboardButton(text=f"🗡 Взять: {data['name']}", callback_data=f"al:weapon_eq:{key}")])
        else:
            rows.append([InlineKeyboardButton(text=f"🛒 Купить: {data['name']}", callback_data=f"al:weapon_buy:{key}")])

    rows.append([InlineKeyboardButton(text="⬅️ Назад в королевство", callback_data="al:kingdom")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

@router.callback_query(F.data == "al:shop")
async def cb_shop(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text, kb = build_shop_view(callback.from_user.id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data.startswith("al:armor_buy:"))
async def cb_armor_buy(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    armor_key = callback.data.split(":")[2]
    if armor_key not in ARMORS:
        await callback.answer("Неизвестная броня.", show_alert=True)
        return

    player = get_alliance_player(user_id)
    owned = get_owned_armors(player)
    if armor_key in owned:
        await callback.answer("Эта броня уже куплена!", show_alert=True)
        return

    data = ARMORS[armor_key]
    deduct = {k: -v for k, v in data["cost"].items()}
    if not modify_resources(user_id, deduct, reason=f"Покупка: {data['name']}"):
        await callback.answer(f"❌ Недостаточно ресурсов! Нужно: {format_cost(data['cost'])}.", show_alert=True)
        return

    owned.append(armor_key)
    eq = player["equipped_armor"] or ""
    if eq not in ARMORS or data["defense"] > ARMORS[eq]["defense"]:
        eq = armor_key

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "UPDATE alliance_players SET owned_armors = ?, equipped_armor = ? WHERE user_id = ?",
            (",".join(owned), eq, user_id),
        )
        conn.commit()

    await callback.answer(f"✅ Куплена {data['name']}! (+{data['defense']} к защите)", show_alert=True)
    text, kb = build_shop_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

@router.callback_query(F.data.startswith("al:armor_eq:"))
async def cb_armor_equip(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    armor_key = callback.data.split(":")[2]
    player = get_alliance_player(user_id)
    owned = get_owned_armors(player)
    if armor_key not in owned:
        await callback.answer("Сначала купите эту броню!", show_alert=True)
        return
    if player["equipped_armor"] == armor_key:
        await callback.answer("Эта броня уже надета.", show_alert=False)
        return

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE alliance_players SET equipped_armor = ? WHERE user_id = ?", (armor_key, user_id))
        conn.commit()

    await callback.answer(f"👕 Надета: {ARMORS[armor_key]['name']}!", show_alert=True)
    text, kb = build_shop_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

@router.callback_query(F.data.startswith("al:weapon_buy:"))
async def cb_weapon_buy(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    weapon_key = callback.data.split(":")[2]
    if weapon_key not in WEAPONS:
        await callback.answer("Неизвестное оружие.", show_alert=True)
        return

    player = get_alliance_player(user_id)
    owned = get_owned_weapons(player)
    if weapon_key in owned:
        await callback.answer("Это оружие уже куплено!", show_alert=True)
        return

    data = WEAPONS[weapon_key]
    deduct = {k: -v for k, v in data["cost"].items()}
    if not modify_resources(user_id, deduct, reason=f"Покупка: {data['name']}"):
        await callback.answer(f"❌ Недостаточно ресурсов! Нужно: {format_cost(data['cost'])}.", show_alert=True)
        return

    owned.append(weapon_key)
    eq = player["equipped_weapon"] or ""
    if eq not in WEAPONS or data["damage"] > WEAPONS[eq]["damage"]:
        eq = weapon_key

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "UPDATE alliance_players SET owned_weapons = ?, equipped_weapon = ? WHERE user_id = ?",
            (",".join(owned), eq, user_id),
        )
        conn.commit()

    await callback.answer(f"✅ Куплен {data['name']}! (+{data['damage']} к урону)", show_alert=True)
    text, kb = build_shop_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

@router.callback_query(F.data.startswith("al:weapon_eq:"))
async def cb_weapon_equip(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    weapon_key = callback.data.split(":")[2]
    player = get_alliance_player(user_id)
    owned = get_owned_weapons(player)
    if weapon_key not in owned:
        await callback.answer("Сначала купите это оружие!", show_alert=True)
        return
    if player["equipped_weapon"] == weapon_key:
        await callback.answer("Это оружие уже экипировано.", show_alert=False)
        return

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE alliance_players SET equipped_weapon = ? WHERE user_id = ?", (weapon_key, user_id))
        conn.commit()

    await callback.answer(f"🗡 Экипирован: {WEAPONS[weapon_key]['name']}!", show_alert=True)
    text, kb = build_shop_view(user_id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

# --- УПРАВЛЕНИЕ МОНЕТАМИ (ВЛАДЕЛЕЦ) ---
@router.message(F.chat.type == "private", F.text == "💰 Управление монетами")
async def owner_coins_menu(message: Message):
    if message.from_user.id != OWNER_ID:
        return
    await message.answer(
        "<b>💰 Управление монетами (Альянс)</b>\nВыберите действие:",
        parse_mode="HTML",
        reply_markup=get_owner_coins_keyboard(),
    )

@router.callback_query(F.data == "owner_coins:give")
async def cb_owner_give_coins(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != OWNER_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_give_coin_user_id)
    await callback.message.answer("Введите Telegram ID или @юзернейм пользователя, которому хотите выдать монеты:")
    await callback.answer()

@router.callback_query(F.data == "owner_coins:take")
async def cb_owner_take_coins(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != OWNER_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_take_coin_user_id)
    await callback.message.answer("Введите Telegram ID или @юзернейм пользователя, у которого хотите забрать монеты:")
    await callback.answer()

@router.message(AdminStates.waiting_give_coin_user_id)
async def ask_give_coin_amount(message: Message, state: FSMContext):
    kind, val = parse_user_identifier(message.text)
    if kind is None:
        await message.answer("❌ Введите корректный Telegram ID или @юзернейм. Попробуйте ещё раз:")
        return
    user = find_user_by_identifier(message.text)
    if not user:
        await message.answer(
            "❌ Пользователь не найден в базе бота. "
            "Попросите его сначала написать /start (или сообщение в чате с ботом), либо укажите его Telegram ID."
        )
        await state.clear()
        return
    target_id = user["user_id"]
    await state.update_data(target_id=target_id)
    await state.set_state(AdminStates.waiting_give_coin_amount)
    await message.answer(
        f"Пользователь: {format_user_label(user)}\nВведите количество монет для начисления:",
        parse_mode="HTML",
    )

@router.message(AdminStates.waiting_give_coin_amount)
async def process_give_coin_amount(message: Message, state: FSMContext):
    try:
        amount = int(message.text)
        if amount <= 0:
            raise ValueError
    except (TypeError, ValueError):
        await message.answer("❌ Введите целое положительное число:")
        return
    data = await state.get_data()
    target_id = data["target_id"]
    user = get_user(target_id)
    _, delta, new_bal = add_coins(target_id, amount, reason="Выдано владельцем")
    await state.clear()
    await message.answer(
        f"✅ Начислено <b>+{delta}</b> монет пользователю {format_user_label(user, target_id)}.\n"
        f"Текущий баланс: <b>{new_bal}</b>",
        parse_mode="HTML",
    )

@router.message(AdminStates.waiting_take_coin_user_id)
async def ask_take_coin_amount(message: Message, state: FSMContext):
    kind, val = parse_user_identifier(message.text)
    if kind is None:
        await message.answer("❌ Введите корректный Telegram ID или @юзернейм. Попробуйте ещё раз:")
        return
    user = find_user_by_identifier(message.text)
    if not user:
        await message.answer(
            "❌ Пользователь не найден в базе бота. "
            "Попросите его сначала написать /start (или сообщение в чате с ботом), либо укажите его Telegram ID."
        )
        await state.clear()
        return
    target_id = user["user_id"]
    player = get_alliance_player(target_id)
    await state.update_data(target_id=target_id)
    await state.set_state(AdminStates.waiting_take_coin_amount)
    await message.answer(
        f"Пользователь: {format_user_label(user)}\n"
        f"У пользователя сейчас <b>{player['coins']}</b> монет.\n"
        f"Введите количество монет для списания:",
        parse_mode="HTML",
    )

@router.message(AdminStates.waiting_take_coin_amount)
async def process_take_coin_amount(message: Message, state: FSMContext):
    try:
        amount = int(message.text)
        if amount <= 0:
            raise ValueError
    except (TypeError, ValueError):
        await message.answer("❌ Введите целое положительное число:")
        return
    data = await state.get_data()
    target_id = data["target_id"]
    user = get_user(target_id)
    _, delta, new_bal = add_coins(target_id, -amount, reason="Забрано владельцем")
    await state.clear()
    await message.answer(
        f"✅ Списано <b>{delta}</b> монет у пользователя {format_user_label(user, target_id)}.\n"
        f"Текущий баланс: <b>{new_bal}</b>",
        parse_mode="HTML",
    )

# ================= ПОКУПКА БИЛЕТОВ, ЧАТЫ, ПРОФИЛЬ, ИСТОРИИ =================
@router.message(F.chat.type == "private", F.text == "🛒 Купить билеты")
async def buy_tickets(message: Message):
    if not await ensure_subscribed_message(message):
        return
    await message.answer(
        "Билеты — наградная и донатная валюта. Они начисляются за следующие действия:\n"
        "1. за победу в мини-играх в чате (КНБ или Крестики-нолики на билеты) вы получите 1 билет\n"
        "2. каждые 24 часа вы получаете 1 билет автоматически\n"
        f"3. за каждого приглашённого друга по реферальной ссылке (+{REFERRAL_REWARD_TICKETS} билет и +{REFERRAL_REWARD_COINS} монет)\n\n"
        "Один билет стоит 5 рублей\n"
        "10 билетов = 45 рублей\n"
        "25 билетов = 100 рублей\n\n"
        "для покупки писать лично @yuiimp3"
    )

@router.message(F.chat.type == "private", F.text == "💬 Список чатов")
async def show_chats_list(message: Message):
    if not await ensure_subscribed_message(message):
        return
    text = await build_chats_list_text()
    await message.answer(text, parse_mode="HTML", disable_web_page_preview=True)

@router.callback_query(F.data == "show_chats")
async def cb_show_chats(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text = await build_chats_list_text()
    await callback.message.answer(text, parse_mode="HTML", disable_web_page_preview=True)
    await callback.answer()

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
    player = get_alliance_player(message.from_user.id)
    role = get_role(message.from_user.id)
    total_msgs, day_msgs = get_message_stats(message.from_user.id)
    safe_channel = html.escape(user["channel_link"] or "Не указана")
    ref_count = user["referral_count"] or 0

    if role == "owner":
        text = (
            "<b>👑 Профиль владельца</b>\n\n"
            f"• Юзернейм: {html.escape(user['username'])}\n"
            f"• ID: <code>{user['user_id']}</code>\n"
            f"• 🎟 Билетов: <b>{user['tickets']}</b>\n"
            f"• 🪙 Монет: <b>{player['coins']}</b>\n"
            f"• 👥 Рефералов: <b>{ref_count}</b>\n"
            f"• Сообщений за сутки: <b>{day_msgs}</b>\n"
            f"• Сообщений за всё время: <b>{total_msgs}</b>"
        )
    elif role == "admin":
        text = (
            "<b>👤 Профиль администратора</b>\n\n"
            f"• Юзернейм: {html.escape(user['username'])}\n"
            f"• ID: <code>{user['user_id']}</code>\n"
            f"• Канал: {safe_channel}\n"
            f"• 🎟 Билетов: <b>{user['tickets']}</b>\n"
            f"• 🪙 Монет: <b>{player['coins']}</b>\n"
            f"• 👥 Рефералов: <b>{ref_count}</b>\n"
            f"• Сообщений за сутки: <b>{day_msgs}</b>\n"
            f"• Сообщений за всё время: <b>{total_msgs}</b>"
        )
    else:
        text = (
            "<b>👤 Ваш профиль</b>\n\n"
            f"• Юзернейм: {html.escape(user['username'])}\n"
            f"• ID: <code>{user['user_id']}</code>\n"
            f"• 🎟 Билетов: <b>{user['tickets']}</b>\n"
            f"• 🪙 Монет: <b>{player['coins']}</b>\n"
            f"• 👥 Рефералов: <b>{ref_count}</b>\n"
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
                f"• {w['created_at']} — {html.escape(w['username'])} (<code>{w['user_id']}</code>, {w['role']})\n"
                f"  Сторона: {w['choice']}{prize_str}"
            )
        else:
            lines.append(f"• {w['created_at']} — победа ({w['choice']}){prize_str}")

    await message.answer("\n".join(lines), parse_mode="HTML")

def format_ticket_history_text(rows, is_global: bool) -> str:
    if not rows:
        return "История начисления и списания билетов пока пуста."

    title = (
        "<b>📊 История билетов (все операции, последние 20):</b>\n"
        if is_global
        else "<b>📊 Ваша история билетов (последние 20):</b>\n"
    )
    lines = [title]
    for r in rows:
        sign = f"+{r['delta']}" if r["delta"] > 0 else f"{r['delta']}"
        icon = "🟢" if r["delta"] > 0 else "🔴"
        reason = html.escape(r["reason"] or "")
        if is_global:
            uname = html.escape(r["username"] or "Без юзернейма")
            lines.append(
                f"{icon} {r['created_at']} — {uname} (<code>{r['user_id']}</code>)\n"
                f"  <b>{sign}</b> билет. | {reason} (баланс: {r['balance_after']})"
            )
        else:
            lines.append(
                f"{icon} {r['created_at']} — <b>{sign}</b> билет. | {reason} (баланс: {r['balance_after']})"
            )
    return "\n".join(lines)

@router.message(F.chat.type == "private", F.text == "📊 История билетов")
async def show_ticket_history(message: Message):
    if not await ensure_subscribed_message(message):
        return
    user_id = message.from_user.id
    role = get_role(user_id)

    if role == "owner":
        rows = get_ticket_history(user_id=None, limit=20)
        text = format_ticket_history_text(rows, is_global=True)
        await message.answer(text, parse_mode="HTML", reply_markup=get_ticket_history_owner_keyboard("all"))
    else:
        rows = get_ticket_history(user_id=user_id, limit=20)
        text = format_ticket_history_text(rows, is_global=False)
        await message.answer(text, parse_mode="HTML")

@router.callback_query(F.data.startswith("th:"))
async def cb_ticket_history_toggle(callback: CallbackQuery):
    if callback.from_user.id != OWNER_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    mode = callback.data.split(":")[1]
    if mode == "my":
        rows = get_ticket_history(user_id=OWNER_ID, limit=20)
        text = format_ticket_history_text(rows, is_global=False)
    else:
        rows = get_ticket_history(user_id=None, limit=20)
        text = format_ticket_history_text(rows, is_global=True)
    try:
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=get_ticket_history_owner_keyboard(mode),
        )
    except Exception:
        pass
    await callback.answer()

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
@router.message(F.chat.type == "private", F.text == "ℹ️ Информация по боту")
async def show_bot_info(message: Message):
    if message.from_user.id != OWNER_ID:
        return
    s = get_bot_info_stats()

    breakdown_lines = []
    for stars in sorted(s["prize_breakdown"].keys()):
        breakdown_lines.append(f"  • {stars} ⭐ — {s['prize_breakdown'][stars]} раз")
    breakdown_text = "\n".join(breakdown_lines) if breakdown_lines else "  • Пока нет выигрышей"

    text = (
        "<b>ℹ️ Информация по боту</b>\n\n"
        "<b>🪙 Монетка:</b>\n"
        f"• Выиграно звёзд всего: <b>{s['total_stars']} ⭐</b>\n"
        f"• Всего побед: <b>{s['coin_wins_count']}</b>\n"
        f"{breakdown_text}\n\n"
        "<b>🎟 Потрачено билетов по играм:</b>\n"
        f"• 🪙 Монетка: <b>{s['coin_spent']}</b> билет(ов)\n"
        f"• ✂️ КНБ: <b>{s['rps_spent']}</b> билет(ов) (списано у проигравших)\n"
        f"• ❌⭕ Крестики-нолики: <b>{s['ttt_spent']}</b> билет(ов) (списано у проигравших)\n"
        f"• Итого билетов потрачено: <b>{s['total_spent']}</b> билет(ов)\n\n"
        "<b>🪙 Оборот монет в мини-играх (списано у проигравших):</b>\n"
        f"• ✂️ КНБ: <b>{s['rps_coins_spent']}</b> монет\n"
        f"• ❌⭕ Крестики-нолики: <b>{s['ttt_coins_spent']}</b> монет\n\n"
        "<b>📈 Общая статистика:</b>\n"
        f"• Пользователей в базе: <b>{s['total_users']}</b> (нажали /start: <b>{s['started_users']}</b>)\n"
        f"• Приглашено по рефералке: <b>{s['total_referrals']}</b>\n"
        f"• Администраторов: <b>{s['admins_count']}</b>\n"
        f"• Чатов с ботом: <b>{s['groups_count']}</b>"
    )
    await message.answer(text, parse_mode="HTML")

@router.message(F.chat.type == "private", F.text == "➕ Добавить админа")
async def ask_add_admin(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    await state.set_state(AdminStates.waiting_add_admin_id)
    await message.answer("Введите Telegram ID или @юзернейм пользователя, которого хотите сделать администратором:")

@router.message(AdminStates.waiting_add_admin_id)
async def process_add_admin(message: Message, state: FSMContext):
    kind, val = parse_user_identifier(message.text)
    if kind is None:
        await message.answer("❌ Введите корректный Telegram ID или @юзернейм. Попробуйте ещё раз:")
        return

    if kind == "id":
        target_id = val
        target_user = get_user(target_id)
    else:
        target_user = find_user_by_identifier(message.text)
        if not target_user:
            await message.answer(
                f"❌ Пользователь {html.escape(val)} не найден в базе бота.\n"
                f"Попросите его сначала написать /start (или сообщение в чате с ботом), либо укажите его Telegram ID.",
                parse_mode="HTML",
            )
            await state.clear()
            return
        target_id = target_user["user_id"]

    if target_id == OWNER_ID:
        await message.answer("Вы уже Владелец.")
        await state.clear()
        return

    set_role(target_id, "admin")
    target_user = get_user(target_id)
    await state.clear()
    await message.answer(
        f"✅ Пользователь {format_user_label(target_user, target_id)} назначен администратором.",
        parse_mode="HTML",
    )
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
    await message.answer("Введите Telegram ID или @юзернейм администратора, которого хотите удалить:")

@router.message(AdminStates.waiting_remove_admin_id)
async def process_remove_admin(message: Message, state: FSMContext):
    kind, val = parse_user_identifier(message.text)
    if kind is None:
        await message.answer("❌ Введите корректный Telegram ID или @юзернейм. Попробуйте ещё раз:")
        return

    if kind == "id":
        target_id = val
        target_user = get_user(target_id)
    else:
        target_user = find_user_by_identifier(message.text)
        if not target_user:
            await message.answer(
                f"❌ Пользователь {html.escape(val)} не найден в базе бота. "
                f"Укажите его Telegram ID или проверьте правильность @юзернейма.",
                parse_mode="HTML",
            )
            await state.clear()
            return
        target_id = target_user["user_id"]

    set_role(target_id, "user")
    target_user = get_user(target_id)
    await state.clear()
    await message.answer(
        f"✅ Пользователь {format_user_label(target_user, target_id)} удалён из администраторов.",
        parse_mode="HTML",
    )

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
            f"• ID: <code>{a['user_id']}</code> | {html.escape(a['username'])}\n"
            f"  Канал: {html.escape(a['channel_link'] or 'Не указана')}\n"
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

# ================= УПРАВЛЕНИЕ БИЛЕТАМИ (ВЛАДЕЛЕЦ) =================
@router.message(F.chat.type == "private", F.text == "🎟 Билеты")
async def owner_tickets_menu(message: Message):
    if message.from_user.id != OWNER_ID:
        return
    await message.answer(
        "<b>🎟 Управление билетами</b>\nВыберите действие:",
        parse_mode="HTML",
        reply_markup=get_owner_tickets_keyboard(),
    )

@router.callback_query(F.data == "owner_tickets:give")
async def cb_owner_give_tickets(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != OWNER_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_ticket_user_id)
    await callback.message.answer("Введите Telegram ID или @юзернейм пользователя, которому хотите дать билеты:")
    await callback.answer()

@router.callback_query(F.data == "owner_tickets:take")
async def cb_owner_take_tickets(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != OWNER_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_take_ticket_user_id)
    await callback.message.answer("Введите Telegram ID или @юзернейм пользователя, у которого хотите забрать билеты:")
    await callback.answer()

@router.callback_query(F.data == "owner_tickets:give_all")
async def cb_owner_give_all_tickets(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != OWNER_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    users = get_started_users()
    if not users:
        await callback.answer("Нет пользователей, нажавших /start в боте.", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_give_all_tickets_amount)
    await callback.message.answer(
        f"Введите количество билетов, которое хотите выдать ВСЕМ пользователям, нажавшим /start ({len(users)} чел.):"
    )
    await callback.answer()

@router.message(AdminStates.waiting_give_all_tickets_amount)
async def process_give_all_tickets_amount(message: Message, state: FSMContext):
    try:
        amount = int(message.text)
        if amount <= 0:
            raise ValueError
    except (TypeError, ValueError):
        await message.answer("❌ Введите целое положительное число:")
        return

    users = get_started_users()
    await state.clear()
    if not users:
        await message.answer("Нет пользователей, нажавших /start в боте.")
        return

    count = 0
    notified = 0
    for u in users:
        uid = u["user_id"]
        ok, delta, new_balance = add_tickets(uid, amount, reason="Массовая выдача владельцем")
        if ok:
            count += 1
            if uid != OWNER_ID:
                try:
                    await bot.send_message(
                        uid,
                        f"🎁 Владелец начислил всем игрокам по <b>+{delta}</b> билет(ов)!\n"
                        f"Текущий баланс: <b>{new_balance}</b>",
                        parse_mode="HTML",
                    )
                    notified += 1
                except Exception:
                    pass

    await message.answer(
        f"✅ Начислено по <b>+{amount}</b> билет(ов) для <b>{count}</b> пользователей.\n"
        f"Уведомлений доставлено: {notified}.",
        parse_mode="HTML",
    )

@router.message(AdminStates.waiting_ticket_user_id)
async def ask_ticket_amount(message: Message, state: FSMContext):
    kind, val = parse_user_identifier(message.text)
    if kind is None:
        await message.answer("❌ Введите корректный Telegram ID или @юзернейм. Попробуйте ещё раз:")
        return
    user = find_user_by_identifier(message.text)
    if not user:
        await message.answer(
            "❌ Пользователь не найден в базе бота. "
            "Попросите его сначала написать /start (или сообщение в чате с ботом), либо укажите его Telegram ID."
        )
        await state.clear()
        return
    target_id = user["user_id"]
    await state.update_data(target_id=target_id)
    await state.set_state(AdminStates.waiting_ticket_amount)
    await message.answer(
        f"Пользователь: {format_user_label(user)}\n"
        f"Введите количество билетов для начисления (целое положительное число):",
        parse_mode="HTML",
    )

@router.message(AdminStates.waiting_ticket_amount)
async def process_ticket_amount(message: Message, state: FSMContext):
    try:
        amount = int(message.text)
        if amount <= 0:
            raise ValueError
    except (TypeError, ValueError):
        await message.answer("❌ Введите целое положительное число:")
        return

    data = await state.get_data()
    target_id = data["target_id"]
    user = get_user(target_id)
    _, delta, new_balance = add_tickets(target_id, amount, reason="Выдано владельцем")
    await state.clear()

    await message.answer(
        f"✅ Начислено <b>+{delta}</b> билет(ов) пользователю {format_user_label(user, target_id)}.\n"
        f"Текущий баланс: <b>{new_balance}</b>",
        parse_mode="HTML",
    )
    if target_id != OWNER_ID and user and user["started"] == 1:
        try:
            await bot.send_message(
                target_id,
                f"🎟 Владелец начислил вам <b>+{delta}</b> билет(ов)!\n"
                f"Текущий баланс: <b>{new_balance}</b>",
                parse_mode="HTML",
            )
        except Exception:
            pass

@router.message(AdminStates.waiting_take_ticket_user_id)
async def ask_take_ticket_amount(message: Message, state: FSMContext):
    kind, val = parse_user_identifier(message.text)
    if kind is None:
        await message.answer("❌ Введите корректный Telegram ID или @юзернейм. Попробуйте ещё раз:")
        return
    user = find_user_by_identifier(message.text)
    if not user:
        await message.answer(
            "❌ Пользователь не найден в базе бота. "
            "Попросите его сначала написать /start (или сообщение в чате с ботом), либо укажите его Telegram ID."
        )
        await state.clear()
        return
    target_id = user["user_id"]
    await state.update_data(target_id=target_id)
    await state.set_state(AdminStates.waiting_take_ticket_amount)
    await message.answer(
        f"Пользователь: {format_user_label(user)}\n"
        f"У пользователя сейчас <b>{user['tickets']}</b> билет(ов).\n"
        f"Введите количество билетов, которое хотите забрать (целое положительное число):",
        parse_mode="HTML",
    )

@router.message(AdminStates.waiting_take_ticket_amount)
async def process_take_ticket_amount(message: Message, state: FSMContext):
    try:
        amount = int(message.text)
        if amount <= 0:
            raise ValueError
    except (TypeError, ValueError):
        await message.answer("❌ Введите целое положительное число:")
        return

    data = await state.get_data()
    target_id = data["target_id"]
    user = get_user(target_id)
    _, delta, new_balance = add_tickets(target_id, -amount, reason="Забрано владельцем")
    await state.clear()

    if delta == 0:
        await message.answer(
            f"ℹ️ У пользователя {format_user_label(user, target_id)} уже 0 билетов, списывать нечего.",
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"✅ Списано <b>{delta}</b> билет(ов) у пользователя {format_user_label(user, target_id)}.\n"
        f"Текущий баланс: <b>{new_balance}</b>",
        parse_mode="HTML",
    )
    if target_id != OWNER_ID and user and user["started"] == 1:
        try:
            await bot.send_message(
                target_id,
                f"🎟 Владелец списал у вас <b>{delta}</b> билет(ов).\n"
                f"Текущий баланс: <b>{new_balance}</b>",
                parse_mode="HTML",
            )
        except Exception:
            pass

# ================= РАЗДЕЛ «МИНИ-ИГРЫ» И ТАБЛИЦЫ ЛИДЕРОВ =================
@router.message(F.chat.type == "private", F.text == "🎮 Мини-игры")
async def show_minigames_menu(message: Message):
    if not await ensure_subscribed_message(message):
        return
    await message.answer(
        "<b>🎮 Мини-игры</b>\n"
        "• <b>Монетка</b> — только за билеты (шанс выиграть звёзды)\n"
        "• <b>КНБ</b> и <b>Крестики-нолики</b> — за билеты, монеты или бесплатно (0 монет) в чатах\n\n"
        "Выберите игру или таблицу лидеров ниже:",
        parse_mode="HTML",
        reply_markup=get_minigames_keyboard(),
    )

@router.callback_query(F.data == "menu:minigames")
async def cb_minigames_menu(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    await callback.message.edit_text(
        "<b>🎮 Мини-игры</b>\n"
        "• <b>Монетка</b> — только за билеты (шанс выиграть звёзды)\n"
        "• <b>КНБ</b> и <b>Крестики-нолики</b> — за билеты, монеты или бесплатно (0 монет) в чатах\n\n"
        "Выберите игру или таблицу лидеров ниже:",
        parse_mode="HTML",
        reply_markup=get_minigames_keyboard(),
    )
    await callback.answer()

@router.callback_query(F.data == "lb:menu")
async def cb_leaderboard_menu(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    await callback.message.edit_text(
        "<b>🏆 Таблицы лидеров</b>\nВыберите игру:",
        parse_mode="HTML",
        reply_markup=get_leaderboard_menu_keyboard(),
    )
    await callback.answer()

@router.callback_query(F.data.startswith("lb:"))
async def cb_show_leaderboard(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    game_key = callback.data.split(":")[1]
    if game_key not in {"coin", "rps", "ttt"}:
        await callback.answer()
        return
    text = build_leaderboard_text(game_key)
    try:
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=get_leaderboard_keyboard(game_key),
        )
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data.startswith("lb_new:"))
async def cb_show_leaderboard_new(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    game_key = callback.data.split(":")[1]
    if game_key not in {"coin", "rps", "ttt"}:
        await callback.answer()
        return
    text = build_leaderboard_text(game_key)
    await callback.message.answer(
        text,
        parse_mode="HTML",
        reply_markup=get_leaderboard_keyboard(game_key),
    )
    await callback.answer()

@router.callback_query(F.data == "menu:rps")
async def cb_rps_info(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text = (
        "<b>✂️ Игра «Камень, ножницы, бумага» (КНБ)</b>\n\n"
        "Игра проводится в групповых чатах, где добавлен бот.\n\n"
        "<b>Как сыграть:</b>\n"
        "• Перейдите в любой чат из списка ниже.\n"
        "• Ответом на сообщение игрока: <code>/rps</code> (1 билет), <code>/rps монеты 10</code> или <code>/rps монеты 0</code> (бесплатно).\n"
        "• По @юзернейму: <code>/rps @username</code> или <code>/rps @username монеты 10</code>.\n"
        "• По ID: <code>/rps 123456789</code> или <code>/rps 123456789 монеты 10</code>.\n"
        "• Также работает команда <code>/knb</code>.\n"
        "• Оба игрока выбирают Камень, Ножницы или Бумагу кнопками.\n\n"
        "<b>Условия:</b>\n"
        "• Для игры на билеты или монеты (&gt;0) оба игрока должны нажать /start в боте.\n"
        "• Игра на <b>0 монет</b> — бесплатная, без списания и начисления баланса.\n"
        "• Победитель получает ставку от проигравшего. При ничьей баланс не меняется."
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=get_chat_game_info_keyboard("rps"))
    await callback.answer()

@router.callback_query(F.data == "menu:ttt")
async def cb_ttt_info(callback: CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    text = (
        "<b>❌⭕ Игра «Крестики-нолики»</b>\n\n"
        "Игра проводится в групповых чатах, где добавлен бот.\n\n"
        "<b>Как сыграть:</b>\n"
        "• Перейдите в любой чат из списка ниже.\n"
        "• Ответом на сообщение игрока: <code>/ttt</code> (1 билет), <code>/ttt монеты 10</code> или <code>/ttt монеты 0</code> (бесплатно).\n"
        "• По @юзернейму: <code>/ttt @username</code> или <code>/ttt @username монеты 10</code>.\n"
        "• По ID: <code>/ttt 123456789</code> или <code>/ttt 123456789 монеты 10</code>.\n"
        "• Также работает команда <code>/xo</code>.\n"
        "• Игроки ходят по очереди на поле 3×3: первый ходит ❌, второй — ⭕.\n\n"
        "<b>Условия:</b>\n"
        "• Для игры на билеты или монеты (&gt;0) оба игрока должны нажать /start в боте.\n"
        "• Игра на <b>0 монет</b> — бесплатная, без списания и начисления баланса.\n"
        "• Победитель получает ставку от проигравшего. При ничьей баланс не меняется."
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=get_chat_game_info_keyboard("ttt"))
    await callback.answer()

# ================= МИНИ-ИГРА «МОНЕТКА» (ТОЛЬКО БИЛЕТЫ) =================
@router.callback_query(F.data == "menu:coin")
async def cb_start_coin_game(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_subscribed(user_id):
        await callback.answer(f"Сначала подпишитесь на {REQUIRED_CHANNEL}!", show_alert=True)
        return
    register_or_update_user(user_id, callback.from_user.username, callback.from_user.full_name, mark_started=True)
    user = get_user(user_id)

    if user["tickets"] < 1:
        await callback.answer("❌ У вас недостаточно билетов для игры (нужен 1 билет).", show_alert=True)
        return

    await callback.message.edit_text(
        f"🪙 <b>Мини-игра «Монетка»</b>\n"
        f"Стоимость игры: <b>1 билет</b> (только за билеты; у вас: {user['tickets']}).\n\n"
        f"<b>Возможные призы:</b>\n"
        f"• 15 звёзд — 11%\n"
        f"• 25 звёзд — 7%\n"
        f"• 50 звёзд — 2%\n"
        f"• 100 звёзд — 0.5%\n\n"
        f"Выберите сторону:",
        parse_mode="HTML",
        reply_markup=get_coin_keyboard(),
    )
    await callback.answer()

def roll_coin_prize() -> str | None:
    r = random.random()
    if r < 0.005:
        return "100 звёзд ⭐"
    elif r < 0.025:
        return "50 звёзд ⭐"
    elif r < 0.095:
        return "25 звёзд ⭐"
    elif r < 0.205:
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

    _, _, new_balance = add_tickets(user_id, -1, reason="Ставка в «Монетке»")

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
            f"Осталось билетов: <b>{new_balance}</b>",
            parse_mode="HTML",
            reply_markup=get_coin_result_keyboard(),
        )
        if user_id != OWNER_ID:
            try:
                await bot.send_message(
                    OWNER_ID,
                    f"🏆 <b>Победа в мини-игре «Монетка»!</b>\n\n"
                    f"• ID: <code>{user_id}</code>\n"
                    f"• Юзернейм: {html.escape(user['username'])}\n"
                    f"• Роль: <b>{role_text}</b>\n"
                    f"• Приз: <b>{prize}</b>",
                    parse_mode="HTML",
                )
            except Exception:
                pass

        for chat_id in get_win_notify_groups():
            try:
                await bot.send_message(
                    chat_id,
                    f"🎉 <b>У нас победитель в «Монетке»!</b>\n"
                    f"Игрок {html.escape(user['username'])} выиграл <b>{prize}</b>!",
                    parse_mode="HTML",
                )
            except Exception:
                pass
    else:
        await callback.message.edit_text(
            f"Вы выбрали: <b>{names[choice]}</b>\n"
            f"Выпало: <b>{names[result]}</b>\n\n"
            f"😔 <b>К сожалению, вы проиграли.</b>\n"
            f"Осталось билетов: <b>{new_balance}</b>",
            parse_mode="HTML",
            reply_markup=get_coin_result_keyboard(),
        )
    await callback.answer()

# ================= КОМАНДА «АЛЬЯНС» (СПИСОК ВСЕХ КОМАНД) =================
@router.message(F.text.func(lambda t: isinstance(t, str) and t.strip().lower() == "альянс"))
async def cmd_alliance(message: Message):
    if message.chat.type == "private":
        if not await ensure_subscribed_message(message):
            return
    else:
        save_group(message.chat.id, message.chat.title, message.chat.username)

    role = get_role(message.from_user.id)
    text = (
        "<b>📜 Все главные команды бота «Альянс»:</b>\n\n"
        "<b>Команды:</b>\n"
        "• <code>/start</code> — открыть главное меню (в ЛС бота)\n"
        "• <code>альянс</code> — показать список всех команд\n"
        "• <code>/top</code> или <code>/stats</code> — топ общительности участников чата\n"
        "• <code>/rps</code> или <code>/knb</code> — вызов в «КНБ» на 1 билет (ответом, по @юзернейму или ID)\n"
        "• <code>/rps @username монеты 10</code> — вызов в «КНБ» на монеты (<code>0</code> — бесплатная игра)\n"
        "• <code>/ttt</code> или <code>/xo</code> — вызов в «Крестики-нолики» на 1 билет (ответом, по @юзернейму или ID)\n"
        "• <code>/ttt @username монеты 10</code> — вызов в «Крестики-нолики» на монеты (<code>0</code> — бесплатная игра)\n"
        "• <code>/win_notify_off</code> / <code>/win_notify_on</code> — выключить/включить рассылку выигрышей в чате (для владельца, админов бота и админов чата)\n\n"
        "<b>Разделы меню (в ЛС бота):</b>\n"
        "• ⚔️ <b>Альянс</b> — главная игра (персонаж, королевство, поход за монетами, Лесопилка, Шахта, Кузница, магазин оружия и брони)\n"
        "• 👤 <b>Мой профиль</b> — ID, юзернейм, билеты, монеты, рефералы и статистика сообщений\n"
        "• 👥 <b>Рефералы</b> — ваша ссылка, список приглашённых, бонусы и топ рефоводов\n"
        "• 🎮 <b>Мини-игры</b> — «Монетка» (за билеты), «КНБ», «Крестики-нолики» и таблицы лидеров\n"
        "• 🛒 <b>Купить билеты</b> — способы получения и цены билетов\n"
        "• 💬 <b>Список чатов</b> — все чаты, где добавлен бот\n"
        "• 📊 <b>История билетов</b> — начисления и списания билетов\n"
        "• 📜 <b>История выигрышей</b> — победы в «Монетке»"
    )
    if role == "admin" and message.chat.type == "private":
        text += "\n• 🔗 <b>Изменить канал</b> — обновить ссылку на ваш канал"
    elif role == "owner" and message.chat.type == "private":
        text += (
            "\n\n<b>Для владельца:</b>\n"
            "• 🎟 <b>Билеты</b> — дать билеты, забрать билеты (по ID или @юзернейму) или выдать всем\n"
            "• 💰 <b>Управление монетами</b> (в меню «Альянс») — дать или забрать монеты (по ID или @юзернейму)\n"
            "• ℹ️ <b>Информация по боту</b> — выигранные звёзды, потраченные билеты, монеты и рефералы\n"
            "• 👑 <b>Профили админов</b> — список всех администраторов\n"
            "• ➕ / ➖ <b>Добавить / Удалить админа</b> (по ID или @юзернейму)\n"
            "• 📢 <b>Рассылка админам</b> / 📣 <b>Рассылка всем</b>\n"
            "• 💬 <b>Написать в чаты</b> — рассылка во все группы"
        )
    await message.answer(text, parse_mode="HTML")

# ================= СТАТИСТИКА ОБЩИТЕЛЬНОСТИ В ЧАТЕ =================
@router.message(F.chat.type.in_({"group", "supergroup"}), Command("top", "stats"))
async def cmd_chat_stats(message: Message):
    save_group(message.chat.id, message.chat.title, message.chat.username)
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
    save_group(message.chat.id, message.chat.title, message.chat.username)

    info = await resolve_pvp_challenge(message, "/rps")
    if not info:
        return

    u_challenger = info["u_challenger"]
    u_opponent = info["u_opponent"]
    currency = info["currency"]
    bet = info["bet"]
    stake_label = info["stake_label"]
    is_free = info["is_free"]

    game_id = uuid.uuid4().hex[:8]
    rps_games[game_id] = {
        "chat_id": message.chat.id,
        "p1_id": u_challenger["user_id"],
        "p2_id": u_opponent["user_id"],
        "p1_name": format_display_name(u_challenger),
        "p2_name": format_display_name(u_opponent),
        "currency": currency,
        "bet": bet,
        "is_free": is_free,
        "choices": {},
    }

    if is_free:
        stake_line = f"Ставка: <b>{stake_label}</b>\n\n"
        footer = FREE_GAME_FOOTER
    else:
        stake_line = f"Ставка: <b>{stake_label}</b> (победитель +{stake_label}, проигравший -{stake_label})\n\n"
        footer = ""

    await message.reply(
        f"⚔️ <b>Вызов в «Камень, ножницы, бумагу»!</b>\n"
        f"{stake_line}"
        f"• {rps_games[game_id]['p1_name']}: ⏳ выбирает...\n"
        f"• {rps_games[game_id]['p2_name']}: ⏳ выбирает..."
        f"{footer}",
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
    footer = FREE_GAME_FOOTER if game.get("is_free") else ""
    await callback.message.edit_text(f"❌ Дуэль в «Камень, ножницы, бумагу» отменена.{footer}")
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

    currency = game["currency"]
    bet = game["bet"]
    is_free = game.get("is_free", currency == "coins" and bet == 0)
    stake_label = "0 монет (бесплатная игра)" if is_free else ("1 билет" if currency == "tickets" else f"{bet} монет")
    footer = FREE_GAME_FOOTER if is_free else ""

    if len(game["choices"]) < 2:
        p1_status = "✅ выбрал" if game["p1_id"] in game["choices"] else "⏳ выбирает..."
        p2_status = "✅ выбрал" if game["p2_id"] in game["choices"] else "⏳ выбирает..."
        await callback.message.edit_text(
            f"⚔️ <b>Дуэль «Камень, ножницы, бумага»!</b>\n"
            f"Ставка: <b>{stake_label}</b>\n\n"
            f"• {game['p1_name']}: {p1_status}\n"
            f"• {game['p2_name']}: {p2_status}"
            f"{footer}",
            parse_mode="HTML",
            reply_markup=get_rps_keyboard(game_id),
        )
        return

    rps_games.pop(game_id, None)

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

    if not is_free:
        if currency == "tickets":
            u1 = get_user(game["p1_id"])
            u2 = get_user(game["p2_id"])
            if not u1 or not u2 or u1["tickets"] < bet or u2["tickets"] < bet:
                await callback.message.edit_text("❌ Игра отменена: у одного из игроков закончились билеты.")
                return
        else:
            p1 = get_alliance_player(game["p1_id"])
            p2 = get_alliance_player(game["p2_id"])
            if p1["coins"] < bet or p2["coins"] < bet:
                await callback.message.edit_text("❌ Игра отменена: у одного из игроков недостаточно монет.")
                return

    if m1 == m2:
        if is_free:
            await callback.message.edit_text(
                header + f"🤝 <b>Ничья!</b>{footer}",
                parse_mode="HTML",
            )
        else:
            word = "Билеты" if currency == "tickets" else "Монеты"
            await callback.message.edit_text(
                header + f"🤝 <b>Ничья!</b> {word} остаются у игроков.",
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

    if is_free:
        await callback.message.edit_text(
            header
            + f"🏆 Победитель: <b>{winner_name}</b>\n"
            + f"😔 Проигравший: <b>{loser_name}</b>"
            + footer,
            parse_mode="HTML",
        )
        return

    if currency == "tickets":
        _, _, w_balance = add_tickets(winner_id, bet, reason="Победа в КНБ")
        _, _, l_balance = add_tickets(loser_id, -bet, reason="Проигрыш в КНБ")
    else:
        _, _, w_balance = add_coins(winner_id, bet, reason="Победа в КНБ (монеты)")
        _, _, l_balance = add_coins(loser_id, -bet, reason="Проигрыш в КНБ (монеты)")

    await callback.message.edit_text(
        header
        + f"🏆 Победитель: <b>{winner_name}</b> (+{stake_label}, баланс: {w_balance})\n"
        + f"😔 Проигравший: <b>{loser_name}</b> (-{stake_label}, баланс: {l_balance})",
        parse_mode="HTML",
    )

# ================= ИГРА «КРЕСТИКИ-НОЛИКИ» В ЧАТЕ =================
@router.message(F.chat.type.in_({"group", "supergroup"}), Command("ttt", "xo"))
async def cmd_ttt_challenge(message: Message):
    save_group(message.chat.id, message.chat.title, message.chat.username)

    info = await resolve_pvp_challenge(message, "/ttt")
    if not info:
        return

    u_challenger = info["u_challenger"]
    u_opponent = info["u_opponent"]
    currency = info["currency"]
    bet = info["bet"]
    stake_label = info["stake_label"]
    is_free = info["is_free"]

    game_id = uuid.uuid4().hex[:8]
    board = [""] * 9
    ttt_games[game_id] = {
        "chat_id": message.chat.id,
        "x_id": u_challenger["user_id"],
        "o_id": u_opponent["user_id"],
        "x_name": format_display_name(u_challenger),
        "o_name": format_display_name(u_opponent),
        "currency": currency,
        "bet": bet,
        "is_free": is_free,
        "turn": "X",
        "board": board,
    }

    if is_free:
        stake_line = f"Ставка: <b>{stake_label}</b>\n\n"
        footer = FREE_GAME_FOOTER
    else:
        stake_line = f"Ставка: <b>{stake_label}</b> (победитель +{stake_label}, проигравший -{stake_label})\n\n"
        footer = ""

    await message.reply(
        f"❌⭕ <b>Вызов в «Крестики-нолики»!</b>\n"
        f"{stake_line}"
        f"• ❌ {ttt_games[game_id]['x_name']}\n"
        f"• ⭕ {ttt_games[game_id]['o_name']}\n\n"
        f"Ход: <b>❌ {ttt_games[game_id]['x_name']}</b>"
        f"{footer}",
        parse_mode="HTML",
        reply_markup=get_ttt_keyboard(game_id, board),
    )

@router.callback_query(F.data.startswith("ttt_cancel:"))
async def cb_ttt_cancel(callback: CallbackQuery):
    game_id = callback.data.split(":")[1]
    game = ttt_games.get(game_id)
    if not game:
        await callback.answer("Игра уже завершена или отменена.", show_alert=True)
        return

    user_id = callback.from_user.id
    if user_id not in (game["x_id"], game["o_id"]):
        await callback.answer("Вы не участвуете в этой игре!", show_alert=True)
        return

    ttt_games.pop(game_id, None)
    footer = FREE_GAME_FOOTER if game.get("is_free") else ""
    await callback.message.edit_text(f"❌ Игра «Крестики-нолики» отменена.{footer}")
    await callback.answer()

@router.callback_query(F.data.startswith("ttt:"))
async def cb_ttt_move(callback: CallbackQuery):
    _, game_id, idx_str = callback.data.split(":")
    idx = int(idx_str)
    game = ttt_games.get(game_id)
    if not game:
        await callback.answer("Эта игра уже завершена.", show_alert=True)
        return

    user_id = callback.from_user.id
    if user_id not in (game["x_id"], game["o_id"]):
        await callback.answer("Эта игра не для вас!", show_alert=True)
        return

    current_turn = game["turn"]
    expected_user = game["x_id"] if current_turn == "X" else game["o_id"]
    if user_id != expected_user:
        await callback.answer("Сейчас не ваш ход!", show_alert=True)
        return

    if game["board"][idx] != "":
        await callback.answer("Эта клетка уже занята!", show_alert=True)
        return

    currency = game["currency"]
    bet = game["bet"]
    is_free = game.get("is_free", currency == "coins" and bet == 0)
    stake_label = "0 монет (бесплатная игра)" if is_free else ("1 билет" if currency == "tickets" else f"{bet} монет")
    footer = FREE_GAME_FOOTER if is_free else ""

    game["board"][idx] = current_turn
    result = check_ttt_winner(game["board"])

    if result is None:
        next_turn = "O" if current_turn == "X" else "X"
        game["turn"] = next_turn
        next_name = game["o_name"] if next_turn == "O" else game["x_name"]
        next_sym = "⭕" if next_turn == "O" else "❌"
        await callback.message.edit_text(
            f"❌⭕ <b>Игра «Крестики-нолики»</b>\n"
            f"Ставка: <b>{stake_label}</b>\n\n"
            f"• ❌ {game['x_name']}\n"
            f"• ⭕ {game['o_name']}\n\n"
            f"Ход: <b>{next_sym} {next_name}</b>"
            f"{footer}",
            parse_mode="HTML",
            reply_markup=get_ttt_keyboard(game_id, game["board"]),
        )
        await callback.answer()
        return

    ttt_games.pop(game_id, None)
    symbols = {"": "⬜️", "X": "❌", "O": "⭕"}
    board_text = "\n".join(
        "".join(symbols[game["board"][r * 3 + c]] for c in range(3)) for r in range(3)
    )
    header = (
        f"❌⭕ <b>Итоги «Крестики-нолики»:</b>\n\n"
        f"{board_text}\n\n"
        f"• ❌ {game['x_name']}\n"
        f"• ⭕ {game['o_name']}\n\n"
    )

    if result == "draw":
        if is_free:
            await callback.message.edit_text(
                header + f"🤝 <b>Ничья!</b>{footer}",
                parse_mode="HTML",
            )
        else:
            word = "Билеты" if currency == "tickets" else "Монеты"
            await callback.message.edit_text(
                header + f"🤝 <b>Ничья!</b> {word} остаются у игроков.",
                parse_mode="HTML",
            )
        await callback.answer()
        return

    if not is_free:
        if currency == "tickets":
            u_x = get_user(game["x_id"])
            u_o = get_user(game["o_id"])
            if not u_x or not u_o or u_x["tickets"] < bet or u_o["tickets"] < bet:
                await callback.message.edit_text(
                    header + "❌ Игра отменена: у одного из игроков закончились билеты.",
                    parse_mode="HTML",
                )
                await callback.answer()
                return
        else:
            p_x = get_alliance_player(game["x_id"])
            p_o = get_alliance_player(game["o_id"])
            if p_x["coins"] < bet or p_o["coins"] < bet:
                await callback.message.edit_text(
                    header + "❌ Игра отменена: у одного из игроков недостаточно монет.",
                    parse_mode="HTML",
                )
                await callback.answer()
                return

    if result == "X":
        winner_id, loser_id = game["x_id"], game["o_id"]
        winner_name, loser_name = game["x_name"], game["o_name"]
    else:
        winner_id, loser_id = game["o_id"], game["x_id"]
        winner_name, loser_name = game["o_name"], game["x_name"]

    if is_free:
        await callback.message.edit_text(
            header
            + f"🏆 Победитель: <b>{winner_name}</b>\n"
            + f"😔 Проигравший: <b>{loser_name}</b>"
            + footer,
            parse_mode="HTML",
        )
        await callback.answer()
        return

    if currency == "tickets":
        _, _, w_balance = add_tickets(winner_id, bet, reason="Победа в Крестики-нолики")
        _, _, l_balance = add_tickets(loser_id, -bet, reason="Проигрыш в Крестики-нолики")
    else:
        _, _, w_balance = add_coins(winner_id, bet, reason="Победа в Крестики-нолики (монеты)")
        _, _, l_balance = add_coins(loser_id, -bet, reason="Проигрыш в Крестики-нолики (монеты)")

    await callback.message.edit_text(
        header
        + f"🏆 Победитель: <b>{winner_name}</b> (+{stake_label}, баланс: {w_balance})\n"
        + f"😔 Проигравший: <b>{loser_name}</b> (-{stake_label}, баланс: {l_balance})",
        parse_mode="HTML",
    )
    await callback.answer()

# ================= ПОДСЧЁТ СООБЩЕНИЙ В ЧАТЕ =================
@router.message(F.chat.type.in_({"group", "supergroup"}) & F.text)
async def track_group_message(message: Message):
    save_group(message.chat.id, message.chat.title, message.chat.username)

    if not message.from_user or message.from_user.is_bot:
        return

    if message.text.strip().startswith("/"):
        return

    user_id = message.from_user.id

    now = time.monotonic()
    last_time = last_message_time.get(user_id, 0.0)
    if now - last_time < ANTIFLOOD_SECONDS:
        return

    last_message_time[user_id] = now
    register_or_update_user(
        user_id,
        message.from_user.username,
        message.from_user.full_name,
        mark_started=False,
    )
    record_message(user_id, message.chat.id)

# ================= ФОНОВАЯ ВЫДАЧА +1 БИЛЕТА КАЖДЫЕ 24 ЧАСА =================
async def daily_tickets_loop():
    while True:
        try:
            now_ts = int(time.time())
            created_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            with sqlite3.connect(DB_PATH) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT user_id, username, tickets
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
                    uname = u["username"] or "Без юзернейма"
                    cursor.execute(
                        "UPDATE users SET tickets = ?, last_daily_ticket = ? WHERE user_id = ?",
                        (new_tickets, now_ts, u["user_id"]),
                    )
                    cursor.execute(
                        """
                        INSERT INTO ticket_history (user_id, username, delta, balance_after, reason, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (u["user_id"], uname, 1, new_tickets, "Ежедневный бонус (24ч)", created_at),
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
