"""
Telegram-бот с меню по схеме:
Старт → Меню → Профиль / Заработать / Support

Реферальная система:
  - пригласивший получает $0.50 за каждого нового друга
  - приглашённый друг получает $0.30 при первом запуске по ссылке

Бонус за подписку на каналы:
  - каналы предлагаются по очереди из списка CHANNELS
  - после проверки подписки на канал приходит уведомление,
    и через 15 минут начисляется $0.50
    (перед начислением подписка проверяется повторно)
  - после этого предлагается подписаться на следующий канал из списка

ВАЖНО: чтобы проверка подписки работала, бот должен быть
добавлен в КАЖДЫЙ канал из CHANNELS как АДМИНИСТРАТОР!

Библиотека: aiogram 3.x
Установка: pip install aiogram
Запуск:    python bot.py
"""

import asyncio
import json
import logging
import os
import time

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, CommandObject
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)

BOT_TOKEN = "8611554744:AAG0DbXP4p-YIlWmmUrlJa3NCCEgiw0tBfQ"

# Файл, в который сохраняются балансы и прочие данные
DATA_FILE = "data.json"

# Каналы для подписки. Бонус начисляется за каждый канал по очереди:
# сначала пользователю предлагается подписаться на CHANNELS[0], после
# начисления бонуса — на CHANNELS[1], и так далее.
#
# link — ссылка-приглашение (кнопка "Перейти в канал")
# id   — числовой ID канала (вида -100xxxxxxxxxxx), нужен для проверки подписки.
#        Узнать его: перешлите любой пост из канала этому боту в личные сообщения —
#        бот ответит числовым ID.
CHANNELS: list[dict] = [
    {"link": "https://t.me/+fRdYw6ubFsI5NjY6", "id": -1002366047545},
    {"link": "https://t.me/+iPfFFYQGlncxNDAy", "id": -1003928073411},
    {"link": "https://t.me/+-Gmll5ulSMBiN2Yy", "id": -1003966548527},
]

# Размеры бонусов (в долларах)
REFERRER_BONUS = 0.50    # тому, кто пригласил друга
FRIEND_BONUS = 0.30      # тому, кто пришёл по ссылке
SUB_BONUS = 0.50         # за подписку на канал
SUB_DELAY = 15 * 60      # задержка начисления: 15 минут (в секундах)

logging.basicConfig(level=logging.INFO)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Данные хранятся в памяти и сохраняются в JSON-файл DATA_FILE,
# поэтому при перезапуске бота баланс и таймеры не теряются.
# Для большой нагрузки используйте настоящую базу данных (SQLite, PostgreSQL и т.д.)
balances: dict[int, float] = {}        # id пользователя -> баланс
known_users: set[int] = set()          # все, кто уже запускал бота
referrals: dict[int, int] = {}         # id друга -> id пригласившего
ref_counts: dict[int, int] = {}        # id пользователя -> сколько друзей привёл
sub_progress: dict[int, int] = {}      # id пользователя -> индекс след. канала для подписки
sub_pending: dict[int, dict] = {}      # id пользователя -> {"index": int, "credit_at": timestamp}


# ---------- Сохранение / загрузка данных ----------

def save_data() -> None:
    data = {
        "balances": balances,
        "known_users": list(known_users),
        "referrals": referrals,
        "ref_counts": ref_counts,
        "sub_progress": sub_progress,
        "sub_pending": sub_pending,
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_data() -> None:
    if not os.path.exists(DATA_FILE):
        return

    with open(DATA_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    balances.update({int(k): v for k, v in data.get("balances", {}).items()})
    known_users.update(int(uid) for uid in data.get("known_users", []))
    referrals.update({int(k): int(v) for k, v in data.get("referrals", {}).items()})
    ref_counts.update({int(k): v for k, v in data.get("ref_counts", {}).items()})
    sub_progress.update({int(k): v for k, v in data.get("sub_progress", {}).items()})

    for k, v in data.get("sub_pending", {}).items():
        if isinstance(v, dict) and "index" in v and "credit_at" in v:
            sub_pending[int(k)] = {"index": int(v["index"]), "credit_at": float(v["credit_at"])}


# ---------- Клавиатуры ----------

def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👤 Профиль", callback_data="profile")],
        [InlineKeyboardButton(text="💰 Заработать", callback_data="earn")],
        [InlineKeyboardButton(text="🛠 Support", callback_data="support")],
    ])


def profile_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 Баланс — ваш баланс", callback_data="balance")],
        [InlineKeyboardButton(text="📤 Вывод — вывод средств", callback_data="withdraw")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")],
    ])


def earn_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤝 Пригласи друга", callback_data="invite")],
        [InlineKeyboardButton(text="📢 Подписка на канал", callback_data="subscribe")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")],
    ])


def subscribe_kb(channel_link: str) -> InlineKeyboardMarkup:
    # Кнопка-ссылка на канал + кнопка проверки подписки
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Перейти в канал", url=channel_link)],
        [InlineKeyboardButton(text="✅ Я подписался — проверить", callback_data="check_sub")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="earn")],
    ])


def back_kb(to: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=to)],
    ])


# ---------- Вспомогательные функции ----------

async def is_subscribed(user_id: int, channel_id: int) -> bool:
    """Проверяет, подписан ли пользователь на канал."""
    try:
        member = await bot.get_chat_member(channel_id, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception as e:
        logging.warning(f"Не удалось проверить подписку {user_id} на канал {channel_id}: {e}")
        return False


async def credit_sub_bonus_later(user_id: int):
    """Дожидается момента начисления, повторно проверяет подписку и начисляет бонус."""
    pending = sub_pending.get(user_id)
    if pending is None:
        return

    index = pending["index"]
    delay = pending["credit_at"] - time.time()
    if delay > 0:
        await asyncio.sleep(delay)

    channel = CHANNELS[index]

    # Повторная проверка: если человек отписался за эти 15 минут — бонуса нет
    if await is_subscribed(user_id, channel["id"]):
        balances[user_id] = balances.get(user_id, 0.0) + SUB_BONUS
        sub_progress[user_id] = index + 1

        text = (
            f"✅ Вам зачислено <b>+${SUB_BONUS:.2f}</b> за подписку на канал!\n"
            f"Ваш баланс: <b>${balances[user_id]:.2f}</b>"
        )
        if index + 1 < len(CHANNELS):
            text += (
                "\n\n📢 Доступен новый канал для подписки и ещё один бонус!\n"
                "Откройте «Заработать» → «Подписка на канал»."
            )

        try:
            await bot.send_message(user_id, text, parse_mode="HTML")
        except Exception:
            pass
    else:
        try:
            await bot.send_message(
                user_id,
                "❌ Вы отписались от канала, поэтому бонус не был начислен.\n"
                "Подпишитесь снова и нажмите проверку ещё раз.",
            )
        except Exception:
            pass

    sub_pending.pop(user_id, None)
    save_data()


# ---------- Реферальная система ----------

async def process_referral(user_id: int, payload: str | None) -> str:
    """
    Обрабатывает payload из /start.
    Если это валидная реферальная ссылка — начисляет бонусы и возвращает
    текст для нового пользователя. Иначе возвращает "".
    Все шаги проверки логируются, чтобы было видно, на каком из них отказ.
    """
    if not payload:
        logging.info(f"/start от {user_id} без реферального payload")
        return ""

    try:
        referrer_id = int(payload)
    except ValueError:
        logging.info(f"/start от {user_id}: payload {payload!r} — не ID пользователя")
        return ""

    if referrer_id == user_id:
        logging.info(f"/start от {user_id}: переход по собственной ссылке, бонус не начисляется")
        return ""

    if referrer_id not in known_users:
        logging.info(f"/start от {user_id}: пригласивший {referrer_id} не найден среди пользователей бота")
        return ""

    if user_id in referrals:
        logging.info(f"/start от {user_id}: пользователь уже был кем-то приглашён ранее")
        return ""

    balances[referrer_id] = balances.get(referrer_id, 0.0) + REFERRER_BONUS
    balances[user_id] = balances.get(user_id, 0.0) + FRIEND_BONUS
    referrals[user_id] = referrer_id
    ref_counts[referrer_id] = ref_counts.get(referrer_id, 0) + 1
    logging.info(f"Реферальный бонус начислен: {referrer_id} -> {user_id}")

    try:
        await bot.send_message(
            referrer_id,
            f"🎉 По вашей ссылке присоединился новый друг!\n"
            f"Вам начислено <b>+${REFERRER_BONUS:.2f}</b>.\n"
            f"Ваш баланс: <b>${balances[referrer_id]:.2f}</b>",
            parse_mode="HTML",
        )
    except Exception as e:
        logging.warning(f"Не удалось отправить уведомление пригласившему {referrer_id}: {e}")

    return (
        f"\n🎁 Вам начислен бонус <b>${FRIEND_BONUS:.2f}</b> "
        f"за переход по приглашению!\n"
    )


# ---------- /start (с обработкой реферальной ссылки) ----------

@dp.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject):
    user_id = message.from_user.id

    known_users.add(user_id)
    balances.setdefault(user_id, 0.0)

    bonus_text = await process_referral(user_id, command.args)

    save_data()
    await message.answer(
        f"Привет, {message.from_user.first_name}! 👋\n"
        f"{bonus_text}\n"
        "Это главное меню. Выберите раздел:",
        reply_markup=main_menu_kb(),
        parse_mode="HTML",
    )


# ---------- ВРЕМЕННЫЙ обработчик: узнать ID канала ----------
# Перешлите любой пост из канала этому боту в личные сообщения —
# он ответит числовым ID канала. Впишите этот ID в CHANNEL_ID выше,
# после чего данный обработчик можно удалить.

@dp.message(F.forward_origin)
async def cmd_get_channel_id(message: Message):
    chat = getattr(message.forward_origin, "chat", None)
    if chat is not None:
        await message.answer(
            f"ID этого канала: <code>{chat.id}</code>\n"
            "Скопируйте его в переменную CHANNEL_ID.",
            parse_mode="HTML",
        )
    else:
        await message.answer("Не удалось определить ID. Перешлите пост из канала.")


# ---------- Главное меню ----------

@dp.callback_query(F.data == "menu")
async def cb_menu(call: CallbackQuery):
    await call.message.edit_text(
        "Главное меню. Выберите раздел:",
        reply_markup=main_menu_kb(),
    )
    await call.answer()


# ---------- Профиль ----------

@dp.callback_query(F.data == "profile")
async def cb_profile(call: CallbackQuery):
    await call.message.edit_text(
        "👤 <b>Профиль</b>\n\nВыберите действие:",
        reply_markup=profile_kb(),
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "balance")
async def cb_balance(call: CallbackQuery):
    balance = balances.get(call.from_user.id, 0.0)
    invited = ref_counts.get(call.from_user.id, 0)
    await call.message.edit_text(
        f"💳 <b>Ваш баланс:</b> ${balance:.2f}\n"
        f"🤝 Приглашено друзей: {invited}",
        reply_markup=back_kb("profile"),
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "withdraw")
async def cb_withdraw(call: CallbackQuery):
    balance = balances.get(call.from_user.id, 0.0)
    await call.message.edit_text(
        "📤 <b>Вывод средств</b>\n\n"
        f"Доступно к выводу: ${balance:.2f}\n\n"
        "Минимальная сумма для вывода: $10.00 писать @helpernikk\n",
        reply_markup=back_kb("profile"),
        parse_mode="HTML",
    )
    await call.answer()


# ---------- Заработать ----------

@dp.callback_query(F.data == "earn")
async def cb_earn(call: CallbackQuery):
    await call.message.edit_text(
        "💰 <b>Заработать</b>\n\nВыберите способ:",
        reply_markup=earn_kb(),
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "invite")
async def cb_invite(call: CallbackQuery):
    me = await bot.get_me()
    ref_link = f"https://t.me/{me.username}?start={call.from_user.id}"
    invited = ref_counts.get(call.from_user.id, 0)
    await call.message.edit_text(
        "🤝 <b>Пригласи друга</b>\n\n"
        f"За каждого друга вы получите <b>${REFERRER_BONUS:.2f}</b>, "
        f"а друг — <b>${FRIEND_BONUS:.2f}</b>!\n\n"
        f"Ваша реферальная ссылка:\n<code>{ref_link}</code>\n\n"
        f"Уже приглашено: {invited}",
        reply_markup=back_kb("earn"),
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "subscribe")
async def cb_subscribe(call: CallbackQuery):
    user_id = call.from_user.id
    index = sub_progress.get(user_id, 0)

    if index >= len(CHANNELS):
        await call.message.edit_text(
            "📢 <b>Подписка на канал</b>\n\n"
            "Вы уже подписались на все доступные каналы и получили бонусы за каждый. "
            "Спасибо! В скором времени добавятся новые каналы! 🎉",
            reply_markup=back_kb("earn"),
            parse_mode="HTML",
        )
        await call.answer()
        return

    channel = CHANNELS[index]
    await call.message.edit_text(
        "📢 <b>Подписка на канал</b>\n\n"
        f"Канал {index + 1} из {len(CHANNELS)}.\n"
        f"Подпишитесь и получите <b>${SUB_BONUS:.2f}</b>!\n\n"
        "1️⃣ Нажмите «Перейти в канал» и подпишитесь\n"
        "2️⃣ Вернитесь сюда и нажмите «Я подписался»",
        reply_markup=subscribe_kb(channel["link"]),
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "check_sub")
async def cb_check_sub(call: CallbackQuery):
    user_id = call.from_user.id
    index = sub_progress.get(user_id, 0)

    # Бонусы за все каналы уже получены
    if index >= len(CHANNELS):
        await call.answer("Вы уже получили бонусы за все каналы 😊", show_alert=True)
        return

    # Бонус уже запланирован, идёт отсчёт 15 минут
    if user_id in sub_pending:
        remaining = int(sub_pending[user_id]["credit_at"] - time.time())
        if remaining > 0:
            minutes, seconds = divmod(remaining, 60)
            await call.answer(
                f"⏳ Осталось {minutes} мин {seconds} сек до начисления бонуса!",
                show_alert=True,
            )
        else:
            await call.answer("⏳ Начисление уже запланировано, подождите немного!", show_alert=True)
        return

    # Проверяем подписку на текущий канал
    channel = CHANNELS[index]
    if not await is_subscribed(user_id, channel["id"]):
        await call.answer("❌ Подписка не найдена. Сначала подпишитесь на канал!", show_alert=True)
        return

    # Подписка подтверждена — планируем начисление через 15 минут
    sub_pending[user_id] = {"index": index, "credit_at": time.time() + SUB_DELAY}
    save_data()
    asyncio.create_task(credit_sub_bonus_later(user_id))

    await call.message.edit_text(
        "✅ <b>Подписка подтверждена!</b>\n\n"
        f"⏳ Через <b>15 минут</b> вам будет зачислено <b>${SUB_BONUS:.2f}</b>.\n"
        "Не отписывайтесь от канала, иначе бонус не придёт 😉\n\n"
        "Уведомление о зачислении придёт автоматически.",
        reply_markup=back_kb("earn"),
        parse_mode="HTML",
    )
    await call.answer()


# ---------- Support ----------

@dp.callback_query(F.data == "support")
async def cb_support(call: CallbackQuery):
    await call.message.edit_text(
        "🛠 <b>Support</b>\n\n"
        "По всем вопросам пишите: @helpernikk",
        reply_markup=back_kb("menu"),
        parse_mode="HTML",
    )
    await call.answer()


# ---------- Запуск ----------

async def main():
    load_data()
    logging.info(
        f"Загружены данные: known_users={len(known_users)}, "
        f"referrals={len(referrals)}, ref_counts={ref_counts}"
    )

    # Восстанавливаем отложенные начисления бонуса за подписку после перезапуска
    for user_id in list(sub_pending):
        asyncio.create_task(credit_sub_bonus_later(user_id))

    for i, channel in enumerate(CHANNELS):
        if channel["id"] == 0:
            logging.warning(
                f"У канала #{i + 1} ({channel['link']}) не задан id! "
                "Проверка подписки для него не будет работать. "
                "Перешлите пост из этого канала боту в личку, чтобы узнать ID."
            )
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
