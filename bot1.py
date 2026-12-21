import asyncio
from datetime import datetime, timedelta
import os
import random
import re
import sqlite3
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeChatAdministrators,
    BotCommandScopeChatMember,
    BotCommandScopeDefault,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiohttp import web

TOKEN = os.getenv("BOT_TOKEN")
ADMIN_IDS = [438944983]
GROUP_CHAT_IDS: list[int] = []

bot = Bot(token=TOKEN)
dp = Dispatcher()

USER_COMMANDS = [
    BotCommand(command="table", description="Таблицы лидеров (месяц и всё время)"),
    BotCommand(command="votes", description="Прогнозы на матч: /votes ID"),
]

ADMIN_COMMANDS = USER_COMMANDS + [
    BotCommand(command="match", description="Создать матч"),
    BotCommand(command="testmatch", description="Создать тестовый матч"),
    BotCommand(command="playoff", description="Создать матч плей-офф"),
    BotCommand(command="adminmatch", description="Создать матч от админа"),
    BotCommand(command="finish", description="Завершить матч: /finish ID исход"),
    BotCommand(command="unfinish", description="Отменить итоги: /unfinish ID"),
    BotCommand(command="delmatch", description="Удалить матч: /delmatch ID"),
    BotCommand(command="addpts", description="Баллы за всё время: /addpts имя баллы"),
    BotCommand(command="addmonth", description="Баллы за месяц: /addmonth имя баллы"),
    BotCommand(command="reset_month", description="Сбросить текущий месяц"),
    BotCommand(command="reset_scores", description="Обнулить таблицы чата"),
    BotCommand(command="clear_matches", description="Очистить матчи чата"),
]

CONFIGURED_ADMIN_CHATS = set()


async def delete_command_message(message: Message, delay: float = 0.0):
    if message.chat.type not in {"group", "supergroup"}:
        print(f"⚠️ Пропущено удаление: chat.type={message.chat.type}")
        return
    try:
        if delay > 0:
            await asyncio.sleep(delay)
        await bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)
        print(f"✅ Удалено сообщение {message.message_id} в чате {message.chat.id}")
    except Exception as exc:
        print(f"❌ Ошибка удаления ({message.chat.id}, {message.message_id}): {exc}")


async def apply_admin_commands_for_chat(chat_id: int):
    scopes = [
        BotCommandScopeChatAdministrators(chat_id=chat_id),
        *[BotCommandScopeChatMember(chat_id=chat_id, user_id=admin_id) for admin_id in ADMIN_IDS],
    ]
    for scope in scopes:
        try:
            await bot.delete_my_commands(scope=scope)
            await bot.set_my_commands(ADMIN_COMMANDS, scope=scope)
        except Exception as exc:
            print(f"⚠️ Не удалось обновить команды для scope {scope}: {exc}")


async def setup_bot_commands():
    await bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault())

    for admin_id in ADMIN_IDS:
        try:
            await bot.delete_my_commands(scope=BotCommandScopeChat(chat_id=admin_id))
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=admin_id))
        except Exception as exc:
            print(f"⚠️ Не удалось обновить команды в личке админа {admin_id}: {exc}")

    for chat_id in GROUP_CHAT_IDS:
        await apply_admin_commands_for_chat(chat_id)
        CONFIGURED_ADMIN_CHATS.add(chat_id)


async def ensure_admin_commands(message: Message):
    if message.chat.type not in {"group", "supergroup"}:
        return
    chat_id = message.chat.id
    await apply_admin_commands_for_chat(chat_id)
    CONFIGURED_ADMIN_CHATS.add(chat_id)


# --- БАЗА ДАННЫХ (SQLite) ---
conn = sqlite3.connect("football_bot_strict.db", check_same_thread=False)
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER,
    match_name TEXT,
    mult_type TEXT DEFAULT 'all',
    multiplier REAL DEFAULT 1.0,
    status TEXT DEFAULT 'active',
    is_test INTEGER DEFAULT 0,
    is_playoff INTEGER DEFAULT 0,
    is_admin_match INTEGER DEFAULT 0,
    admin_stake REAL DEFAULT 1.0,
    extras_order TEXT,
    created_at TEXT
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS predictions (
    user_id INTEGER,
    match_id INTEGER,
    prediction_type TEXT,
    prediction_value TEXT,
    stake_paid REAL DEFAULT 0,
    is_main INTEGER,
    UNIQUE(user_id, match_id, prediction_type, prediction_value)
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS match_rewards (
    match_id INTEGER,
    user_id INTEGER,
    points REAL,
    main_wins INTEGER DEFAULT 0,
    extra_wins INTEGER DEFAULT 0,
    PRIMARY KEY (match_id, user_id)
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS scores (
    user_id INTEGER,
    chat_id INTEGER,
    username TEXT,
    points REAL DEFAULT 0,
    PRIMARY KEY (user_id, chat_id)
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS monthly_scores (
    user_id INTEGER,
    chat_id INTEGER,
    month TEXT,
    points REAL DEFAULT 0,
    main_wins INTEGER DEFAULT 0,
    extra_wins INTEGER DEFAULT 0,
    username TEXT,
    PRIMARY KEY (user_id, chat_id, month)
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS monthly_cycles (
    chat_id INTEGER,
    month TEXT,
    started_at TEXT,
    PRIMARY KEY (chat_id, month)
)
""")
conn.commit()

# --- МИГРАЦИИ И ОБНОВЛЕНИЕ СТРУКТУРЫ ДЛЯ МУЛЬТИЧАТОВ ---
try:
    cursor.execute("ALTER TABLE matches ADD COLUMN chat_id INTEGER DEFAULT 0")
    conn.commit()
except sqlite3.OperationalError:
    pass

try:
    cursor.execute("SELECT chat_id FROM scores LIMIT 1")
except sqlite3.OperationalError:
    cursor.execute(
        "CREATE TABLE IF NOT EXISTS scores_new ("
        "user_id INTEGER, chat_id INTEGER, username TEXT, points REAL DEFAULT 0, "
        "PRIMARY KEY (user_id, chat_id))"
    )
    try:
        cursor.execute("INSERT INTO scores_new (user_id, chat_id, username, points) SELECT user_id, 0, username, points FROM scores")
    except Exception:
        pass
    cursor.execute("DROP TABLE scores")
    cursor.execute("ALTER TABLE scores_new RENAME TO scores")
    conn.commit()

try:
    cursor.execute("SELECT chat_id FROM monthly_scores LIMIT 1")
except sqlite3.OperationalError:
    cursor.execute(
        "CREATE TABLE IF NOT EXISTS monthly_scores_new ("
        "user_id INTEGER, chat_id INTEGER, month TEXT, points REAL DEFAULT 0, "
        "main_wins INTEGER DEFAULT 0, extra_wins INTEGER DEFAULT 0, username TEXT, "
        "PRIMARY KEY (user_id, chat_id, month))"
    )
    try:
        cursor.execute(
            "INSERT INTO monthly_scores_new (user_id, chat_id, month, points, main_wins, extra_wins, username) "
            "SELECT user_id, 0, month, points, 0, 0, username FROM monthly_scores"
        )
    except Exception:
        pass
    cursor.execute("DROP TABLE monthly_scores")
    cursor.execute("ALTER TABLE monthly_scores_new RENAME TO monthly_scores")
    conn.commit()

for col_sql in [
    "ALTER TABLE monthly_scores ADD COLUMN main_wins INTEGER DEFAULT 0",
    "ALTER TABLE monthly_scores ADD COLUMN extra_wins INTEGER DEFAULT 0",
    "ALTER TABLE match_rewards ADD COLUMN main_wins INTEGER DEFAULT 0",
    "ALTER TABLE match_rewards ADD COLUMN extra_wins INTEGER DEFAULT 0",
]:
    try:
        cursor.execute(col_sql)
        conn.commit()
    except sqlite3.OperationalError:
        pass


def ensure_fresh_month(chat_id: int, month: str):
    cursor.execute(
        "SELECT 1 FROM monthly_cycles WHERE chat_id = ? AND month = ?",
        (chat_id, month),
    )
    if not cursor.fetchone():
        cursor.execute(
            "DELETE FROM monthly_scores WHERE chat_id = ? AND month = ?",
            (chat_id, month),
        )
        cursor.execute(
            "INSERT OR IGNORE INTO monthly_cycles (chat_id, month, started_at) VALUES (?, ?, ?)",
            (chat_id, month, datetime.now().isoformat()),
        )
        conn.commit()


# Единый словарь всех дополнительных ставок: ключ -> (Название, базовые очки)
EXTRA_BETS_CONFIG = {
    "no_goals": ("🛡 Матч без голов (0:0)", 6),
    "pen": ("⚡ Пенальти", 3),
    "goal90": ("⏱ Гол >90", 4),
    "btts": ("⚽ Обе забьют", 2),
    "over45": ("🥅 Тотал больше 4.5", 6),
    "over35": ("🥅 Тотал больше 3.5", 4),
    "under25": ("🥅 Тотал меньше 2.5", 3),
    "ht00": ("⏱ 1-й тайм 0-0", 3),
    "red": ("🔴 Красная карточка", 4),
    "goal15": ("⏱ Гол в первые 15 мин", 4),
    "goalboth": ("⚽ Гол в обоих таймах", 3),
    "over25": ("🥅 Тотал больше 2.5", 2),
    "t1clean": ("🛡 К1 сухой матч", 3),
    "t2clean": ("🛡 К2 сухой матч", 3),
    "goal30": ("⏱ Гол в первые 30 мин", 3),
    "comeback": ("🔄 Волевая победа", 4),
    "brace": ("⚽ Дубль игрока", 4),
    "ht_win": ("⏱ Победа в 1-м тайме", 4),
    "own_goal": ("⚽ Автогол", 5),
    "var_cancel": ("📺 VAR / Отмена гола", 2.5),
    "adv_К1": ("🏆 Проход К1", 3),
    "adv_К2": ("🏆 Проход К2", 3),
}

LEGACY_KEY_MAP = {
    "ht": "ht_win",
    "own": "own_goal",
    "no": "no_goals",
    "var": "var_cancel",
}


def normalize_pred_type(p_type: str) -> str:
    return LEGACY_KEY_MAP.get(p_type, p_type)


def decorate_match_name(match_name: str) -> str:
    decorations = {
        "украина": "🇺🇦", "ukraine": "🇺🇦", "англия": "🏴󠁧󠁢󠁥󠁮󠁧󠁿", "england": "🏴󠁧󠁢󠁥󠁮󠁧󠁿",
        "испания": "🇪🇸", "spain": "🇪🇸", "италия": "🇮🇹", "italy": "🇮🇹",
        "германия": "🇩🇪", "germany": "🇩🇪", "франция": "🇫🇷", "france": "🇫🇷",
        "португалия": "🇵🇹", "portugal": "🇵🇹", "нидерланды": "🇳🇱", "netherlands": "🇳🇱",
        "бельгия": "🇧🇪", "belgium": "🇧🇪", "польша": "🇵🇱", "poland": "🇵🇱",
        "турция": "🇹🇷", "turkey": "🇹🇷", "хорватия": "🇭🇷", "croatia": "🇭🇷",
        "дания": "🇩🇰", "denmark": "🇩🇰", "швеция": "🇸🇪", "sweden": "🇸🇪",
        "швейцария": "🇨🇭", "switzerland": "🇨🇭", "австрия": "🇦🇹", "austria": "🇦🇹",
        "сербия": "🇷🇸", "serbia": "🇷🇸", "чехия": "🇨🇿", "czech republic": "🇨🇿",
        "бразилия": "🇧🇷", "brazil": "🇧🇷", "аргентина": "🇦🇷", "argentina": "🇦🇷",
        "уругвай": "🇺🇾", "uruguay": "🇺🇾", "колумбия": "🇨🇴", "colombia": "🇨🇴",
        "мексика": "🇲🇽", "mexico": "🇲🇽", "сша": "🇺🇸", "usa": "🇺🇸",
        "шахтер": "🇺🇦", "динамо": "🇺🇦", "арсенал": "🏴󠁧󠁢󠁥󠁮󠁧󠁿", "реал мадрид": "🇪🇸",
        "барселона": "🇪🇸", "интер": "🇮🇹", "милан": "🇮🇹", "ювентус": "🇮🇹",
        "бавария": "🇩🇪", "псг": "🇫🇷",
    }
    updated_name = match_name
    sorted_keys = sorted(decorations.keys(), key=len, reverse=True)
    for key in sorted_keys:
        emoji = decorations[key]
        if key in updated_name.lower():
            pattern = re.compile(re.escape(key), re.IGNORECASE)
            updated_name = pattern.sub(f"{emoji} \\g<0>", updated_name, count=1)
    return updated_name


def extract_command_args(message: Message, command: CommandObject | None, cmd_prefix: str) -> str:
    if command and command.args is not None:
        return command.args.strip()
    text = (message.text or "").strip()
    if text.startswith(cmd_prefix):
        rest = text[len(cmd_prefix):]
        if rest.startswith("@"):
            rest = rest.split(" ", 1)[1] if " " in rest else ""
        return rest.strip()
    return text.strip()


async def handle_match_creation(
    message: Message,
    command: CommandObject | None = None,
    is_test: int = 0,
    is_playoff: int = 0,
    is_admin_match: int = 0,
):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("❌ У вас нет прав для создания матчей.")
        return

    await ensure_admin_commands(message)

    if is_admin_match:
        cmd_prefix = "/adminmatch"
    else:
        cmd_prefix = "/testmatch" if is_test else ("/playoff" if is_playoff else "/match")

    parts = extract_command_args(message, command, cmd_prefix).split()

    mult_type = "all"
    multiplier = 1.0
    match_name_parts = []

    def is_float(val):
        try:
            float(val)
            return True
        except ValueError:
            return False

    if len(parts) >= 3 and parts[0].lower() in ["all", "t1", "t2"] and is_float(parts[1]):
        mult_type = parts[0].lower()
        multiplier = float(parts[1])
        match_name_parts = parts[2:]
    elif len(parts) >= 2 and is_float(parts[0]):
        multiplier = float(parts[0])
        match_name_parts = parts[1:]
    else:
        match_name_parts = parts

    raw_match_name = " ".join(match_name_parts)
    if not raw_match_name:
        ex_cmd = "/adminmatch" if is_admin_match else ("/testmatch" if is_test else ("/playoff" if is_playoff else "/match"))
        await message.answer(f"⚠️ Укажите название матча!\nПример: `{ex_cmd} Арсенал - Челси`", parse_mode="Markdown")
        return

    match_name = decorate_match_name(raw_match_name)
    chat_id = message.chat.id
    now_time = datetime.now().isoformat()

    base_extra_keys = [k for k in EXTRA_BETS_CONFIG if not k.startswith("adv_")]
    playoff_pool_keys = ["adv_К1", "adv_К2"]

    if is_playoff:
        sampled_keys = playoff_pool_keys + random.sample(base_extra_keys, 6)
        random.shuffle(sampled_keys)
    else:
        sampled_keys = random.sample(base_extra_keys, 8)

    extras_order_str = ",".join(sampled_keys)

    cursor.execute(
        "INSERT INTO matches (chat_id, match_name, mult_type, multiplier, status, is_test, is_playoff, is_admin_match, admin_stake, extras_order, created_at) "
        "VALUES (?, ?, ?, ?, 'active', ?, ?, ?, 1.0, ?, ?)",
        (chat_id, match_name, mult_type, multiplier, is_test, is_playoff, is_admin_match, extras_order_str, now_time),
    )
    conn.commit()
    match_id = cursor.lastrowid

    mult_desc = ""
    if multiplier != 1.0:
        m_str = str(int(multiplier)) if multiplier.is_integer() else str(multiplier)
        mult_desc = f" (🔥 Х{m_str})"

    stake_desc = "\n👑 **МАТЧ ОТ АДМИНА (РИСК)**\n⚖️ Доступно: 1 основной исход и ровно **1 доп. ставка** из списка." if is_admin_match else ""

    if is_test:
        header_text = "🧪 **ТЕСТОВЫЙ МАТЧ**"
    elif is_playoff:
        header_text = f"🏆 **ПЛЕЙ-ОФФ (ID: {match_id})**{mult_desc}"
    elif is_admin_match:
        header_text = f"👑 **МАТЧ ОТ АДМИНА (ID: {match_id})**{mult_desc}"
    else:
        header_text = f"⚽ **МАТЧ (ID: {match_id})**{mult_desc}"

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Сделать прогноз (открыть ставки)", callback_data=f"open_match_{match_id}")]
    ])

    await message.answer(
        f"{header_text}{stake_desc}\n⏳ *Прием прогнозов открыт на 10 часов!*\n\n"
        f"🏟 **{match_name}**\n\n"
        f"👇 *Нажмите кнопку ниже, чтобы сделать прогноз:*",
        reply_markup=keyboard,
        parse_mode="Markdown",
    )
    await delete_command_message(message)


@dp.message(Command("match"))
async def create_match(message: Message, command: CommandObject):
    await handle_match_creation(message, command=command, is_test=0, is_playoff=0, is_admin_match=0)


@dp.message(Command("testmatch"))
async def create_test_match(message: Message, command: CommandObject):
    await handle_match_creation(message, command=command, is_test=1, is_playoff=0, is_admin_match=0)


@dp.message(Command("playoff"))
async def create_playoff_match(message: Message, command: CommandObject):
    await handle_match_creation(message, command=command, is_test=0, is_playoff=1, is_admin_match=0)


@dp.message(Command("adminmatch"))
async def create_admin_match(message: Message, command: CommandObject):
    await handle_match_creation(message, command=command, is_test=0, is_playoff=0, is_admin_match=1)


@dp.message(Command("delmatch"))
async def delete_match(message: Message, command: CommandObject):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("❌ У вас нет прав.")
        return
    await ensure_admin_commands(message)
    args = extract_command_args(message, command, "/delmatch").split()
    if not args or not args[0].isdigit():
        await message.answer("⚠️ Укажите ID матча! Пример: `/delmatch 1`", parse_mode="Markdown")
        return
    match_id = int(args[0])
    cursor.execute("SELECT match_name FROM matches WHERE id = ?", (match_id,))
    match = cursor.fetchone()
    if not match:
        await message.answer(f"❌ Матч с ID `{match_id}` не найден.", parse_mode="Markdown")
        return
    match_name = match[0]
    cursor.execute("DELETE FROM predictions WHERE match_id = ?", (match_id,))
    cursor.execute("DELETE FROM match_rewards WHERE match_id = ?", (match_id,))
    cursor.execute("DELETE FROM matches WHERE id = ?", (match_id,))
    conn.commit()
    await message.answer(f"🗑 **Матч успешно удален!**\n🏟 *{match_name}* (ID: {match_id})", parse_mode="Markdown")
    await delete_command_message(message)


@dp.callback_query(F.data.startswith("open_match_"))
async def open_match_bets(callback: CallbackQuery):
    match_id = int(callback.data.split("_")[2])
    cursor.execute(
        "SELECT match_name, mult_type, multiplier, is_test, is_playoff, is_admin_match, extras_order, created_at, status "
        "FROM matches WHERE id = ?",
        (match_id,),
    )
    match = cursor.fetchone()
    if not match:
        await callback.answer("❌ Матч не найден!", show_alert=True)
        return

    match_name, mult_type, multiplier, is_test, is_playoff, is_admin_match, extras_order_str, created_at_str, status = match
    is_admin = callback.from_user.id in ADMIN_IDS

    try:
        match_created_time = datetime.fromisoformat(created_at_str)
    except Exception:
        match_created_time = datetime.now()

    is_expired = (datetime.now() - match_created_time > timedelta(hours=10)) or (status != "active")

    if is_expired and not is_admin:
        await callback.answer("❌ Время приема прогнозов на этот матч вышло!", show_alert=True)
        return

    def get_pts(base, p_type, val=""):
        calculated = base * multiplier if multiplier != 1.0 else float(base)
        if not is_admin_match and mult_type in ["t1", "t2"]:
            if mult_type == "t1" and (p_type in ["t1clean"] or val == "П1" or val == "К1"):
                calculated *= 0.9
            elif mult_type == "t2" and (p_type in ["t2clean"] or val == "П2" or val == "К2"):
                calculated *= 0.9
            else:
                calculated *= 1.15
        final_pts = min(10.0, max(1.0, calculated)) if not is_admin_match else max(1.0, calculated)
        return int(final_pts) if final_pts.is_integer() else round(final_pts, 1)

    mult_desc = ""
    if multiplier != 1.0:
        m_str = str(int(multiplier)) if multiplier.is_integer() else str(multiplier)
        mult_desc = f" (🔥 Х{m_str})"

    keyboard_rows = [
        [InlineKeyboardButton(text="🏆 ─── ОСНОВНОЙ ИСХОД ─── 🏆", callback_data="header_main")],
        [
            InlineKeyboardButton(text=f"🏠 П1 ({get_pts(3, 'main', 'П1')}б)", callback_data=f"bet_{match_id}_main_П1"),
            InlineKeyboardButton(text=f"✈️ П2 ({get_pts(3, 'main', 'П2')}б)", callback_data=f"bet_{match_id}_main_П2"),
        ],
        [
            InlineKeyboardButton(text=f"🤝 Ничья ({get_pts(5, 'main', 'Ничья')}б)", callback_data=f"bet_{match_id}_main_Ничья"),
        ],
        [InlineKeyboardButton(text="🎯 ─── ДОП. СТАВКИ (выберите 1) ─── 🎯", callback_data="header_extra")],
    ]

    extras_list = extras_order_str.split(",") if extras_order_str else []

    for idx, raw_type in enumerate(extras_list, start=1):
        norm_type = normalize_pred_type(raw_type)
        if norm_type in EXTRA_BETS_CONFIG:
            title, base_p = EXTRA_BETS_CONFIG[norm_type]
            val_marker = "К1" if "К1" in norm_type else ("К2" if "К2" in norm_type else "")
            pts_val = get_pts(base_p, norm_type, val_marker)
            keyboard_rows.append([InlineKeyboardButton(text=f"{idx}. {title} ({pts_val}б)", callback_data=f"bet_{match_id}_{norm_type}")])

    keyboard_rows.append([InlineKeyboardButton(text="◀️ Свернуть прогноз", callback_data=f"close_match_{match_id}")])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_rows)

    if is_test:
        header_text = "🧪 **ТЕСТОВЫЙ МАТЧ**"
    elif is_playoff:
        header_text = f"🏆 **ПЛЕЙ-ОФФ (ID: {match_id})**{mult_desc}"
    elif is_admin_match:
        header_text = f"👑 **МАТЧ ОТ АДМИНА (ID: {match_id})**{mult_desc}"
    else:
        header_text = f"⚽ **МАТЧ (ID: {match_id})**{mult_desc}"

    stake_note = "\n💰 Доступно: 1 основной исход и 1 доп. ставка." if is_admin_match else ""
    status_note = "\n⚠️ *Прием прогнозов закрыт*\n" if is_expired else ""

    try:
        await callback.message.edit_text(
            f"{header_text}{stake_note}\n{status_note}\n"
            f"🏟 **{match_name}**\n\n"
            f"👇 *Сделайте ваш выбор:*",
            reply_markup=keyboard,
            parse_mode="Markdown",
        )
        await callback.answer("🔓 Развернуто!", show_alert=False)
    except Exception:
        await callback.answer("⚠️ Ошибка обновления.", show_alert=True)


@dp.callback_query(F.data.startswith("close_match_"))
async def close_match_bets(callback: CallbackQuery):
    match_id = int(callback.data.split("_")[2])
    cursor.execute("SELECT match_name, is_test, is_playoff, is_admin_match, multiplier FROM matches WHERE id = ?", (match_id,))
    match = cursor.fetchone()
    if not match:
        await callback.answer("❌ Матч не найден!", show_alert=True)
        return

    match_name, is_test, is_playoff, is_admin_match, multiplier = match
    mult_desc = ""
    if multiplier != 1.0:
        m_str = str(int(multiplier)) if multiplier.is_integer() else str(multiplier)
        mult_desc = f" (🔥 Х{m_str})"

    if is_test:
        header_text = "🧪 **ТЕСТОВЫЙ МАТЧ**"
    elif is_playoff:
        header_text = f"🏆 **ПЛЕЙ-ОФФ (ID: {match_id})**{mult_desc}"
    elif is_admin_match:
        header_text = f"👑 **МАТЧ ОТ АДМИНА (ID: {match_id})**{mult_desc}"
    else:
        header_text = f"⚽ **МАТЧ (ID: {match_id})**{mult_desc}"

    stake_desc = "\n👑 **МАТЧ ОТ АДМИНА (РИСК)**" if is_admin_match else ""

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Сделать прогноз (открыть ставки)", callback_data=f"open_match_{match_id}")]
    ])

    try:
        await callback.message.edit_text(
            f"{header_text}{stake_desc}\n⏳ *Прием прогнозов открыт на 10 часов!*\n\n"
            f"🏟 **{match_name}**\n\n"
            f"👇 *Нажмите кнопку ниже, чтобы сделать прогноз:*",
            reply_markup=keyboard,
            parse_mode="Markdown",
        )
        await callback.answer("🔒 Свернуто", show_alert=False)
    except Exception:
        await callback.answer("⚠️ Ошибка.", show_alert=True)


@dp.callback_query(F.data.startswith("header_"))
async def process_header_click(callback: CallbackQuery):
    if callback.data == "header_main":
        await callback.answer("👆 Это блок основного исхода матча", show_alert=False)
    elif callback.data == "header_extra":
        await callback.answer("👇 Вы можете выбрать только 1 дополнительную ставку", show_alert=False)


@dp.callback_query(F.data.startswith("bet_"))
async def process_bet(callback: CallbackQuery):
    parts = callback.data.split("_")
    match_id = int(parts[1])

    if parts[2] == "main":
        pred_type = "main"
        pred_value = parts[3]
    else:
        pred_type = normalize_pred_type("_".join(parts[2:]))
        if pred_type == "adv_К1":
            pred_value = "К1"
        elif pred_type == "adv_К2":
            pred_value = "К2"
        else:
            pred_value = "да"

    user_id = callback.from_user.id
    username = callback.from_user.full_name

    cursor.execute("SELECT status, created_at, is_admin_match, mult_type, multiplier, chat_id FROM matches WHERE id = ?", (match_id,))
    match = cursor.fetchone()
    if not match:
        await callback.answer("❌ Матч не найден!", show_alert=True)
        return

    status, created_at_str, is_admin_match, mult_type, multiplier, chat_id = match[0], match[1], match[2], match[3], match[4], match[5]
    if status != "active":
        await callback.answer("❌ Прием прогнозов закрыт!", show_alert=True)
        return

    try:
        match_created_time = datetime.fromisoformat(created_at_str)
    except Exception:
        match_created_time = datetime.now()

    if datetime.now() - match_created_time > timedelta(hours=10):
        cursor.execute("UPDATE matches SET status = 'finished' WHERE id = ?", (match_id,))
        conn.commit()
        await callback.answer("⏳ Время вышло!", show_alert=True)
        return

    if pred_type == "main":
        cursor.execute("SELECT 1 FROM predictions WHERE user_id = ? AND match_id = ? AND prediction_type = 'main'", (user_id, match_id))
        if cursor.fetchone():
            await callback.answer("❌ Вы уже выбрали основной исход! (доступен только 1)", show_alert=True)
            return
    else:
        cursor.execute("SELECT 1 FROM predictions WHERE user_id = ? AND match_id = ? AND prediction_type != 'main'", (user_id, match_id))
        if cursor.fetchone():
            await callback.answer("❌ Вы уже выбрали дополнительную ставку! (разрешена только 1)", show_alert=True)
            return

    cursor.execute(
        "SELECT 1 FROM predictions WHERE user_id = ? AND match_id = ? AND prediction_type = ? AND prediction_value = ?",
        (user_id, match_id, pred_type, pred_value),
    )
    if cursor.fetchone():
        await callback.answer("❌ Вы уже сделали эту ставку!", show_alert=True)
        return

    def calc_stake_cost():
        if not is_admin_match:
            return 0.0
        if pred_type == "main":
            base = 5.0 if pred_value == "Ничья" else 3.0
        else:
            base = float(EXTRA_BETS_CONFIG.get(pred_type, ("", 3.0))[1])

        calculated = base * multiplier if multiplier != 1.0 else base
        if mult_type in ["t1", "t2"]:
            if mult_type == "t1" and (pred_type in ["t1clean"] or pred_value == "П1" or pred_value == "К1"):
                calculated *= 0.9
            elif mult_type == "t2" and (pred_type in ["t2clean"] or pred_value == "П2" or pred_value == "К2"):
                calculated *= 0.9
            else:
                calculated *= 1.15
        return max(1.0, calculated)

    stake_cost = calc_stake_cost()
    current_month = datetime.now().strftime("%Y-%m")
    ensure_fresh_month(chat_id, current_month)

    if is_admin_match and stake_cost > 0:
        cursor.execute("SELECT points FROM scores WHERE user_id = ? AND chat_id = ?", (user_id, chat_id))
        user_score_row = cursor.fetchone()
        current_user_pts = user_score_row[0] if user_score_row else 0.0

        if current_user_pts < stake_cost:
            cost_str = int(stake_cost) if stake_cost.is_integer() else round(stake_cost, 1)
            await callback.answer(f"❌ Недостаточно баллов для ставки! Нужно: {cost_str} бал.", show_alert=True)
            return

        cursor.execute("UPDATE scores SET points = points - ? WHERE user_id = ? AND chat_id = ?", (stake_cost, user_id, chat_id))
        cursor.execute(
            "UPDATE monthly_scores SET points = points - ? WHERE user_id = ? AND chat_id = ? AND month = ?",
            (stake_cost, user_id, chat_id, current_month),
        )

    try:
        cursor.execute(
            "INSERT INTO predictions (user_id, match_id, prediction_type, prediction_value, stake_paid, is_main) VALUES (?, ?, ?, ?, ?, 0)",
            (user_id, match_id, pred_type, pred_value, stake_cost),
        )
        cursor.execute("INSERT OR IGNORE INTO scores (user_id, chat_id, username, points) VALUES (?, ?, ?, 0.0)", (user_id, chat_id, username))
        cursor.execute("UPDATE scores SET username = ? WHERE user_id = ? AND chat_id = ?", (username, user_id, chat_id))
        conn.commit()

        display_choice = pred_value if pred_type == "main" else EXTRA_BETS_CONFIG.get(pred_type, (pred_value, 0))[0]
        cost_str = int(stake_cost) if stake_cost.is_integer() else round(stake_cost, 1)
        msg_suffix = f"\n💰 Списано со счета: {cost_str} бал." if is_admin_match else ""
        await callback.answer(f"✅ Ставка принята!\nВаш выбор: {display_choice}{msg_suffix}", show_alert=True)
    except Exception:
        if is_admin_match and stake_cost > 0:
            cursor.execute("UPDATE scores SET points = points + ? WHERE user_id = ? AND chat_id = ?", (stake_cost, user_id, chat_id))
            cursor.execute(
                "UPDATE monthly_scores SET points = points + ? WHERE user_id = ? AND chat_id = ? AND month = ?",
                (stake_cost, user_id, chat_id, current_month),
            )
            conn.commit()
        await callback.answer("⚠️ Ошибка сохранения.", show_alert=True)


@dp.message(Command("votes"))
async def show_match_votes(message: Message, command: CommandObject):
    args = extract_command_args(message, command, "/votes").split()
    if not args or not args[0].isdigit():
        await message.answer("⚠️ Укажите ID матча! Пример: `/votes 1`", parse_mode="Markdown")
        return

    match_id = int(args[0])
    cursor.execute("SELECT match_name, is_test, is_playoff, is_admin_match FROM matches WHERE id = ?", (match_id,))
    match = cursor.fetchone()
    if not match:
        await message.answer("❌ Матч с таким ID не найден.")
        return

    match_name, is_test, is_playoff, is_admin_match = match[0], match[1], match[2], match[3]
    test_label = " 🧪 [ТЕСТОВЫЙ]" if is_test else (" 🏆 [ПЛЕЙ-ОФФ]" if is_playoff else (" 👑 [ОТ АДМИНА]" if is_admin_match else ""))

    cursor.execute("SELECT COUNT(DISTINCT user_id) FROM predictions WHERE match_id = ?", (match_id,))
    total_users = cursor.fetchone()[0]

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👁 Показать все ставки (раскрыть)", callback_data=f"toggle_preds_{match_id}_open")]
    ])

    await message.answer(
        f"📋 <b>Прогнозы на матч{test_label} (ID: {match_id}):</b>\n"
        f"🏟 <i>{match_name}</i>\n\n"
        f"👥 Участников сделали прогноз: <b>{total_users}</b>\n"
        f"🔒 <i>Список ставок скрыт для компактности.</i>",
        reply_markup=keyboard,
        parse_mode="HTML",
    )
    await delete_command_message(message)


@dp.callback_query(F.data.startswith("toggle_preds_"))
async def callback_toggle_preds(callback: CallbackQuery):
    parts = callback.data.split("_")
    match_id = int(parts[2])
    action = parts[3]

    cursor.execute("SELECT match_name, is_test, is_playoff, is_admin_match, chat_id FROM matches WHERE id = ?", (match_id,))
    match = cursor.fetchone()
    if not match:
        await callback.answer("❌ Матч не найден!", show_alert=True)
        return

    match_name, is_test, is_playoff, is_admin_match, chat_id = match[0], match[1], match[2], match[3], match[4]
    test_label = " 🧪 [ТЕСТОВЫЙ]" if is_test else (" 🏆 [ПЛЕЙ-ОФФ]" if is_playoff else (" 👑 [ОТ АДМИНА]" if is_admin_match else ""))

    if action == "close":
        cursor.execute("SELECT COUNT(DISTINCT user_id) FROM predictions WHERE match_id = ?", (match_id,))
        total_users = cursor.fetchone()[0]

        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="👁 Показать все ставки (раскрыть)", callback_data=f"toggle_preds_{match_id}_open")]
        ])

        text = (
            f"📋 <b>Прогнозы на матч{test_label} (ID: {match_id}):</b>\n"
            f"🏟 <i>{match_name}</i>\n\n"
            f"👥 Участников сделали прогноз: <b>{total_users}</b>\n"
            f"🔒 <i>Список ставок скрыт для компактности.</i>"
        )
        await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        await callback.answer("🔒 Свернуто", show_alert=False)
        return

    cursor.execute("""
        SELECT p.user_id, s.username, p.prediction_type, p.prediction_value 
        FROM predictions p
        LEFT JOIN scores s ON p.user_id = s.user_id AND s.chat_id = ?
        WHERE p.match_id = ?
    """, (chat_id, match_id))
    predictions = cursor.fetchall()

    if not predictions:
        await callback.answer("📋 Прогнозов пока нет.", show_alert=True)
        return

    users_data = {}
    for uid, uname, raw_p_type, p_val in predictions:
        name = uname if uname else f"ID: {uid}"
        if name not in users_data:
            users_data[name] = []

        p_type = normalize_pred_type(raw_p_type)
        if p_type == "main":
            users_data[name].append(f"Исход: <b>{p_val}</b>")
        else:
            label = EXTRA_BETS_CONFIG.get(p_type, (p_type, 0))[0]
            users_data[name].append(f"<b>{label}</b>")

    text = f"📋 <b>Полные прогнозы на матч{test_label} (ID: {match_id}):</b>\n🏟 <i>{match_name}</i>\n\n"
    for name, bets in users_data.items():
        text += f"👤 <b>{name}</b>:\n  • " + "\n  • ".join(bets) + "\n\n"

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔒 Скрыть ставки (свернуть)", callback_data=f"toggle_preds_{match_id}_close")]
    ])

    try:
        await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        await callback.answer("🔓 Открыто!", show_alert=False)
    except Exception:
        await callback.answer("🔓 Открыто!", show_alert=False)


@dp.message(Command("finish"))
async def finish_match(message: Message, command: CommandObject):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("❌ У вас нет прав.")
        return
    await ensure_admin_commands(message)

    args = extract_command_args(message, command, "/finish").split()
    if not args or not args[0].isdigit():
        await message.answer("⚠️ Укажите ID матча! Пример: `/finish 1 П1 1`", parse_mode="Markdown")
        return

    match_id = int(args[0])
    cursor.execute(
        "SELECT match_name, mult_type, multiplier, status, is_test, is_playoff, is_admin_match, extras_order, chat_id "
        "FROM matches WHERE id = ?",
        (match_id,),
    )
    match = cursor.fetchone()
    if not match:
        await message.answer("❌ Матч с таким ID не найден.")
        return

    match_name, mult_type, multiplier, status, is_test, is_playoff, is_admin_match, extras_order_str, chat_id = match

    if status == "finished":
        await message.answer(
            f"⚠️ Итоги для матча ID `{match_id}` уже подведены!\n"
            f"Если вы ошиблись, сначала отмените их командой: `/unfinish {match_id}`",
            parse_mode="Markdown",
        )
        return

    cursor.execute("UPDATE matches SET status = 'finished' WHERE id = ?", (match_id,))

    real_main = args[1] if len(args) > 1 else "П1"
    real_adv = None
    winning_numbers = set()

    start_index = 2
    if is_playoff and len(args) > 2 and args[2] in ["К1", "К2"]:
        real_adv = args[2]
        start_index = 3

    for arg in args[start_index:]:
        if arg.isdigit():
            winning_numbers.add(int(arg))

    extras_list = extras_order_str.split(",") if extras_order_str else []
    winning_extras = set()

    for num in winning_numbers:
        if 1 <= num <= len(extras_list):
            item_type = normalize_pred_type(extras_list[num - 1])
            winning_extras.add(item_type)

    cursor.execute("SELECT user_id, prediction_type, prediction_value, stake_paid FROM predictions WHERE match_id = ?", (match_id,))
    all_predictions = cursor.fetchall()

    user_bets = {}
    for uid, raw_p_type, p_val, stake_paid in all_predictions:
        p_type = normalize_pred_type(raw_p_type)
        if uid not in user_bets:
            user_bets[uid] = []
        user_bets[uid].append((p_type, p_val, stake_paid))

    winning_extras_names = [EXTRA_BETS_CONFIG.get(ex, (ex, 0))[0] for ex in winning_extras]

    match_type_label = " (ТЕСТОВЫЙ)" if is_test else (" (ПЛЕЙ-ОФФ)" if is_playoff else (" (ОТ АДМИНА — РИСК)" if is_admin_match else ""))
    results_text = (
        f"🏁 **ИТОГИ МАТЧА{match_type_label}: {match_name}**\n"
        f"⚽ Исход: **{real_main}**" + (f" | 🏆 Проход: **{real_adv}**" if is_playoff and real_adv else "") + "\n"
    )
    if winning_extras_names:
        results_text += "🎯 Сыгравшие доп. ставки: " + ", ".join([f"*{n}*" for n in winning_extras_names]) + "\n\n"
    else:
        results_text += "🎯 Доп. ставки не сыграли.\n\n"

    if is_test:
        results_text += "🧪 Это был тестовый матч, очки не начислялись."
        conn.commit()
        await message.answer(results_text, parse_mode="Markdown")
        await delete_command_message(message)
        return

    current_month = datetime.now().strftime("%Y-%m")
    ensure_fresh_month(chat_id, current_month)

    results_text += "🏆 **Результаты игроков:**\n"
    total_winners = 0

    for user_id, bets_list in user_bets.items():
        earned_points = 0.0
        main_wins_count = 0
        extra_wins_count = 0
        details = []

        for p_type, p_val, stake_paid in bets_list:
            is_win = False
            base_p = 0

            if p_type == "main":
                base_p = 5 if p_val == "Ничья" else 3
                if p_val == real_main:
                    is_win = True
            elif p_type in ["adv_К1", "adv_К2"]:
                base_p = 3
                if (real_adv and p_val == real_adv) or (p_type in winning_extras):
                    is_win = True
            else:
                base_p = EXTRA_BETS_CONFIG.get(p_type, ("", 3))[1]
                if p_type in winning_extras and p_val == "да":
                    is_win = True

            if is_win:
                if p_type == "main":
                    main_wins_count += 1
                else:
                    extra_wins_count += 1

                if is_admin_match:
                    pts = stake_paid * 2
                else:
                    calculated = base_p * multiplier if multiplier != 1.0 else float(base_p)
                    if mult_type in ["t1", "t2"]:
                        if mult_type == "t1" and (
                            (p_type == "main" and p_val == "П1")
                            or (p_type == "adv_К1" and p_val == "К1")
                            or (p_type == "t1clean")
                        ):
                            calculated *= 0.9
                        elif mult_type == "t2" and (
                            (p_type == "main" and p_val == "П2")
                            or (p_type == "adv_К2" and p_val == "К2")
                            or (p_type == "t2clean")
                        ):
                            calculated *= 0.9
                        else:
                            calculated *= 1.15
                    pts = min(10.0, max(1.0, calculated))

                earned_points += pts
                p_fmt = int(pts) if pts.is_integer() else round(pts, 1)

                label_name = "Исход" if p_type == "main" else EXTRA_BETS_CONFIG.get(p_type, (p_val, 0))[0]
                details.append(f"{label_name} +{p_fmt}")

        if earned_points > 0:
            total_winners += 1
            cursor.execute(
                "INSERT INTO match_rewards (match_id, user_id, points, main_wins, extra_wins) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(match_id, user_id) DO UPDATE SET points = ?, main_wins = ?, extra_wins = ?",
                (
                    match_id, user_id, earned_points, main_wins_count, extra_wins_count,
                    earned_points, main_wins_count, extra_wins_count,
                ),
            )
            cursor.execute(
                "INSERT OR IGNORE INTO scores (user_id, chat_id, username, points) VALUES (?, ?, 'Игрок', 0.0)",
                (user_id, chat_id),
            )
            cursor.execute("UPDATE scores SET points = points + ? WHERE user_id = ? AND chat_id = ?", (earned_points, user_id, chat_id))

            cursor.execute("SELECT username FROM scores WHERE user_id = ? AND chat_id = ?", (user_id, chat_id))
            uname_row = cursor.fetchone()
            uname = uname_row[0] if uname_row else "Игрок"

            cursor.execute("""
                INSERT INTO monthly_scores (user_id, chat_id, month, username, points, main_wins, extra_wins) 
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, chat_id, month) 
                DO UPDATE SET
                    points = points + ?,
                    main_wins = main_wins + ?,
                    extra_wins = extra_wins + ?,
                    username = ?
            """, (
                user_id, chat_id, current_month, uname, earned_points, main_wins_count, extra_wins_count,
                earned_points, main_wins_count, extra_wins_count, uname,
            ))
            conn.commit()

            cursor.execute("SELECT username, points FROM scores WHERE user_id = ? AND chat_id = ?", (user_id, chat_id))
            user_info = cursor.fetchone()
            total_pts_str = int(user_info[1]) if user_info[1].is_integer() else round(user_info[1], 1)
            results_text += f"👤 {user_info[0]}: {', '.join(details)} (Всего: **{total_pts_str}** бал.)\n"
        else:
            if is_admin_match:
                cursor.execute("SELECT username FROM scores WHERE user_id = ? AND chat_id = ?", (user_id, chat_id))
                uname_row = cursor.fetchone()
                uname = uname_row[0] if uname_row else "Игрок"
                results_text += f"👤 {uname}: ставки не сыграли (сгорели ❌)\n"

    conn.commit()
    if total_winners == 0 and not is_admin_match:
        results_text += "Никто не набрал баллы в этом матче 😢"

    await message.answer(results_text, parse_mode="Markdown")
    await delete_command_message(message)


@dp.message(Command("unfinish"))
async def unfinish_match(message: Message, command: CommandObject):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("❌ У вас нет прав.")
        return
    await ensure_admin_commands(message)

    args = extract_command_args(message, command, "/unfinish").split()
    if not args or not args[0].isdigit():
        await message.answer("⚠️ Укажите ID матча! Пример: `/unfinish 1`", parse_mode="Markdown")
        return

    match_id = int(args[0])
    cursor.execute("SELECT match_name, status, is_admin_match, chat_id FROM matches WHERE id = ?", (match_id,))
    match = cursor.fetchone()
    if not match:
        await message.answer(f"❌ Матч с ID `{match_id}` не найден.", parse_mode="Markdown")
        return

    match_name, status, is_admin_match, chat_id = match[0], match[1], match[2], match[3]
    if status != "finished":
        await message.answer(f"⚠️ Матч ID `{match_id}` не числится завершенным.", parse_mode="Markdown")
        return

    cursor.execute("SELECT user_id, points, main_wins, extra_wins FROM match_rewards WHERE match_id = ?", (match_id,))
    rewards = cursor.fetchall()

    current_month = datetime.now().strftime("%Y-%m")
    ensure_fresh_month(chat_id, current_month)

    for user_id, pts, m_wins, e_wins in rewards:
        cursor.execute("UPDATE scores SET points = MAX(0, points - ?) WHERE user_id = ? AND chat_id = ?", (pts, user_id, chat_id))
        cursor.execute(
            "UPDATE monthly_scores SET "
            "points = MAX(0, points - ?), "
            "main_wins = MAX(0, main_wins - ?), "
            "extra_wins = MAX(0, extra_wins - ?) "
            "WHERE user_id = ? AND chat_id = ? AND month = ?",
            (pts, m_wins or 0, e_wins or 0, user_id, chat_id, current_month),
        )

    if is_admin_match:
        cursor.execute("SELECT user_id, stake_paid FROM predictions WHERE match_id = ?", (match_id,))
        predictors = cursor.fetchall()
        for uid, stake_paid in predictors:
            cursor.execute("UPDATE scores SET points = points + ? WHERE user_id = ? AND chat_id = ?", (stake_paid, uid, chat_id))
            cursor.execute(
                "UPDATE monthly_scores SET points = points + ? WHERE user_id = ? AND chat_id = ? AND month = ?",
                (stake_paid, uid, chat_id, current_month),
            )

    cursor.execute("DELETE FROM match_rewards WHERE match_id = ?", (match_id,))
    cursor.execute("UPDATE matches SET status = 'active' WHERE id = ?", (match_id,))
    conn.commit()

    refund_note = "\n💰 Исходные ставки возвращены игрокам на баланс." if is_admin_match else ""
    await message.answer(
        f"🔄 **Итоги матча отменены!**\n"
        f"🏟 *{match_name}* (ID: {match_id})\n\n"
        f"✅ Начисленные баллы аннулированы.{refund_note} Прием прогнозов возобновлен.",
        parse_mode="Markdown",
    )
    await delete_command_message(message)


@dp.message(Command("addpts"))
async def add_points(message: Message, command: CommandObject):
    if message.from_user.id not in ADMIN_IDS:
        return
    await ensure_admin_commands(message)
    args = extract_command_args(message, command, "/addpts").split()
    if len(args) < 2:
        await message.answer("⚠️ Формат: `/addpts <имя> <баллы>`", parse_mode="Markdown")
        return
    try:
        points_to_set = float(args[-1])
    except ValueError:
        await message.answer("⚠️ Укажите корректное число баллов.", parse_mode="Markdown")
        return

    target_username = " ".join(args[:-1])
    chat_id = message.chat.id

    cursor.execute(
        "SELECT user_id, username FROM scores WHERE chat_id = ? AND username LIKE ?",
        (chat_id, f"%{target_username}%"),
    )
    user = cursor.fetchone()
    if not user:
        current_month = datetime.now().strftime("%Y-%m")
        ensure_fresh_month(chat_id, current_month)
        cursor.execute(
            "SELECT user_id, username FROM monthly_scores WHERE chat_id = ? AND month = ? AND username LIKE ?",
            (chat_id, current_month, f"%{target_username}%"),
        )
        user = cursor.fetchone()
    if not user:
        await message.answer(f"❌ Участник '{target_username}' в этом чате не найден.")
        return

    user_id, found_username = user

    cursor.execute(
        """
        INSERT INTO scores (user_id, chat_id, username, points)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id, chat_id)
        DO UPDATE SET points = ?, username = ?
        """,
        (user_id, chat_id, found_username, points_to_set, points_to_set, found_username),
    )
    conn.commit()

    fmt = lambda v: int(v) if float(v).is_integer() else round(float(v), 1)
    await message.answer(
        f"✅ Игроку **{found_username}** задано за всё время: `{fmt(points_to_set)}` бал.",
        parse_mode="Markdown",
    )
    await delete_command_message(message)


@dp.message(Command("addmonth"))
async def add_month_points(message: Message, command: CommandObject):
    if message.from_user.id not in ADMIN_IDS:
        return
    await ensure_admin_commands(message)
    args = extract_command_args(message, command, "/addmonth").split()
    if len(args) < 2:
        await message.answer("⚠️ Формат: `/addmonth <имя> <баллы>`", parse_mode="Markdown")
        return
    try:
        points_to_set = float(args[-1])
    except ValueError:
        await message.answer("⚠️ Укажите корректное число баллов.", parse_mode="Markdown")
        return

    target_username = " ".join(args[:-1])
    chat_id = message.chat.id
    current_month = datetime.now().strftime("%Y-%m")
    ensure_fresh_month(chat_id, current_month)

    cursor.execute(
        "SELECT user_id, username FROM scores WHERE chat_id = ? AND username LIKE ?",
        (chat_id, f"%{target_username}%"),
    )
    user = cursor.fetchone()
    if not user:
        cursor.execute(
            "SELECT user_id, username FROM monthly_scores WHERE chat_id = ? AND month = ? AND username LIKE ?",
            (chat_id, current_month, f"%{target_username}%"),
        )
        user = cursor.fetchone()
    if not user:
        await message.answer(f"❌ Участник '{target_username}' в этом чате не найден.")
        return

    user_id, found_username = user

    cursor.execute(
        """
        INSERT INTO monthly_scores (user_id, chat_id, month, username, points, main_wins, extra_wins)
        VALUES (?, ?, ?, ?, ?, 0, 0)
        ON CONFLICT(user_id, chat_id, month)
        DO UPDATE SET points = ?, username = ?
        """,
        (user_id, chat_id, current_month, found_username, points_to_set, points_to_set, found_username),
    )
    conn.commit()

    fmt = lambda v: int(v) if float(v).is_integer() else round(float(v), 1)
    await message.answer(
        f"✅ Игроку **{found_username}** задано за месяц ({current_month}): `{fmt(points_to_set)}` бал.",
        parse_mode="Markdown",
    )
    await delete_command_message(message)


@dp.message(Command("reset_month"))
async def reset_month_scores(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    await ensure_admin_commands(message)
    chat_id = message.chat.id
    current_month = datetime.now().strftime("%Y-%m")
    cursor.execute("DELETE FROM monthly_scores WHERE chat_id = ? AND month = ?", (chat_id, current_month))
    conn.commit()
    await message.answer(f"📅 Очки за текущий месяц ({current_month}) для этого чата сброшены!")
    await delete_command_message(message)


@dp.message(Command("reset_scores"))
async def reset_scores(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    await ensure_admin_commands(message)
    chat_id = message.chat.id
    cursor.execute("UPDATE scores SET points = 0 WHERE chat_id = ?", (chat_id,))
    cursor.execute("UPDATE monthly_scores SET points = 0, main_wins = 0, extra_wins = 0 WHERE chat_id = ?", (chat_id,))
    cursor.execute("DELETE FROM match_rewards WHERE match_id IN (SELECT id FROM matches WHERE chat_id = ?)", (chat_id,))
    conn.commit()
    await message.answer("🔄 Таблицы баллов для этого чата обнулены!")
    await delete_command_message(message)


@dp.message(Command("clear_matches"))
async def clear_matches(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    await ensure_admin_commands(message)
    chat_id = message.chat.id
    cursor.execute("DELETE FROM predictions WHERE match_id IN (SELECT id FROM matches WHERE chat_id = ?)", (chat_id,))
    cursor.execute("DELETE FROM match_rewards WHERE match_id IN (SELECT id FROM matches WHERE chat_id = ?)", (chat_id,))
    cursor.execute("DELETE FROM matches WHERE chat_id = ?", (chat_id,))
    conn.commit()
    await message.answer("🗑 База данных матчей для этого чата очищена!")
    await delete_command_message(message)


@dp.message(Command("table"))
async def show_table(message: Message):
    chat_id = message.chat.id
    current_month = datetime.now().strftime("%Y-%m")
    ensure_fresh_month(chat_id, current_month)

    cursor.execute("SELECT username, points FROM scores WHERE chat_id = ? ORDER BY points DESC LIMIT 10", (chat_id,))
    top_all = cursor.fetchall()
    cursor.execute(
        "SELECT username, points, main_wins, extra_wins FROM monthly_scores "
        "WHERE chat_id = ? AND month = ? ORDER BY points DESC LIMIT 10",
        (chat_id, current_month),
    )
    top_month = cursor.fetchall()

    if not top_all and not top_month:
        await message.answer("📊 Таблицы лидеров для этого чата пока пусты.", parse_mode="HTML")
        await delete_command_message(message)
        return

    text = f"📅 <b>СТАТИСТИКА ЗА ТЕКУЩИЙ МЕСЯЦ ({current_month})</b>\n"
    if top_month:
        for i, (uname, pts, m_wins, e_wins) in enumerate(top_month, start=1):
            p_str = int(pts) if pts.is_integer() else round(pts, 1)
            text += f"{i}. {uname or 'Игрок'} — <b>{p_str}</b> бал. (🎯 исх: {m_wins or 0} | ⚡ доп: {e_wins or 0})\n"
    else:
        text += "<i>В этом месяце еще нет начислений.</i>\n"

    text += "\n🏆 <b>ТАБЛИЦА ЛИДЕРОВ ЗА ВСЁ ВРЕМЯ</b>\n"
    if top_all:
        for i, (uname, pts) in enumerate(top_all, start=1):
            p_str = int(pts) if pts.is_integer() else round(pts, 1)
            text += f"{i}. {uname or 'Игрок'} — <b>{p_str}</b> бал.\n"
    else:
        text += "<i>Пусто.</i>"

    await message.answer(text, parse_mode="HTML")
    await delete_command_message(message)


async def handle_ping(request):
    return web.Response(text="Bot is active and running!")


async def run_web_server():
    app = web.Application()
    app.router.add_get("/", handle_ping)
    port = int(os.environ.get("PORT", 10000))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"Веб-сервер запущен на порту {port}")


async def main():
    if not TOKEN:
        print("❌ ОШИБКА: Не задан BOT_TOKEN в переменных окружения!")
        return

    print("Запуск веб-сервера и Telegram бота...")
    asyncio.create_task(run_web_server())

    await setup_bot_commands()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        print("Бот остановлен.")
