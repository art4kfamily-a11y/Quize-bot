import asyncio
import os
import random
import sys
from typing import Any
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

BOT_TOKEN = os.getenv("BOT_TOKEN")
QUESTIONS_URL = os.getenv("QUESTIONS_URL")
TIME_LIMIT_SECONDS = 60

if not BOT_TOKEN or not QUESTIONS_URL:
    sys.exit("Xato: BOT_TOKEN yoki QUESTIONS_URL kiritilmagan!")

sessions: dict[int, dict[str, Any]] = {}


async def fetch_online_questions() -> list[dict[str, Any]]:
    async with aiohttp.ClientSession() as session:
        async with session.get(QUESTIONS_URL, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)
            if not isinstance(data, list) or not data:
                raise ValueError("Savollar ro'yxati bo'sh.")
            return data


def cancel_timer(user_id: int) -> None:
    sess = sessions.get(user_id)
    if sess and sess.get("timer_task") and not sess["timer_task"].done():
        sess["timer_task"].cancel()
        sess["timer_task"] = None


def build_options_kb(q_index: int, options: list[str]) -> InlineKeyboardMarkup:
    letters = ["A", "B", "C", "D"]
    rows = []
    for i, opt in enumerate(options):
        rows.append([
            InlineKeyboardButton(
                text=f"{letters[i]}) {opt}",
                callback_data=f"ans:{q_index}:{i}",
            )
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def start_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Testni boshlash", callback_data="start_test")]]
    )


async def question_timeout(bot: Bot, chat_id: int, user_id: int, round_id: int, q_index: int) -> None:
    try:
        await asyncio.sleep(TIME_LIMIT_SECONDS)
    except asyncio.CancelledError:
        return

    sess = sessions.get(user_id)
    if not sess or sess["round_id"] != round_id or sess["index"] != q_index:
        return

    item = sess["questions"][q_index]
    right_text = item["options"][item["correct"]]
    explanation = item.get("explanation", "")
    msg = f"Vaqt tugadi (60 soniya)!\nTo'g'ri javob: {right_text}"
    if explanation:
        msg += f"\nIzoh: {explanation}"

    await bot.send_message(chat_id, msg)
    sess["index"] += 1
    await send_question(bot, chat_id, user_id)


async def send_question(bot: Bot, chat_id: int, user_id: int) -> None:
    cancel_timer(user_id)
    sess = sessions.get(user_id)
    if not sess:
        return

    idx = sess["index"]
    q_list = sess["questions"]

    if idx >= len(q_list):
        total = len(q_list)
        score = sess["score"]
        percent = round((score / total) * 100) if total else 0
        await bot.send_message(
            chat_id,
            f"Test yakunlandi!\n\nNatija: {score} / {total} ({percent}%)",
            reply_markup=start_kb(),
        )
        return

    item = q_list[idx]
    text = (
        f"Savol {idx + 1}/{len(q_list)}  |  Vaqt: {TIME_LIMIT_SECONDS} soniya\n\n"
        f"{item['q']}"
    )
    kb = build_options_kb(idx, item["options"])
    await bot.send_message(chat_id, text, reply_markup=kb)

    sess["timer_task"] = asyncio.create_task(
        question_timeout(bot, chat_id, user_id, sess["round_id"], idx)
    )


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    cancel_timer(message.from_user.id)
    await message.answer(
        "Salom! Online test botiga xush kelibsiz.\n"
        "Har bir savol uchun 60 soniya vaqt beriladi va savollar tasodifiy tartibda tushadi.",
        reply_markup=start_kb(),
    )


@dp.callback_query(F.data == "start_test")
async def on_start_test(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    chat_id = callback.message.chat.id
    cancel_timer(user_id)
    await callback.answer("Savollar yuklanmoqda...")

    try:
        raw_questions = await fetch_online_questions()
    except Exception as exc:
        await callback.message.answer(f"Savollarni yuklab bo'lmadi: {exc}")
        return

    shuffled = random.sample(raw_questions, k=len(raw_questions))
    prev_round = sessions.get(user_id, {}).get("round_id", 0)

    sessions[user_id] = {
        "questions": shuffled,
        "index": 0,
        "score": 0,
        "timer_task": None,
        "round_id": prev_round + 1,
    }
    await send_question(callback.bot, chat_id, user_id)


@dp.callback_query(F.data.startswith("ans:"))
async def on_answer(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    chat_id = callback.message.chat.id
    sess = sessions.get(user_id)

    if not sess:
        await callback.answer("Test faol emas. Qayta boshlang.", show_alert=False)
        return

    _, q_idx_str, chosen_str = callback.data.split(":")
    q_idx = int(q_idx_str)
    chosen = int(chosen_str)

    if q_idx != sess["index"]:
        await callback.answer("Bu savolning vaqti o'tgan.", show_alert=False)
        return

    cancel_timer(user_id)
    item = sess["questions"][q_idx]
    correct = item["correct"]

    if chosen == correct:
        sess["score"] += 1
        feedback = "To'g'ri!"
    else:
        right_text = item["options"][correct]
        feedback = f"Noto'g'ri. To'g'ri javob: {right_text}"

    await callback.answer(feedback, show_alert=False)

    explanation = item.get("explanation", "")
    result_line = f"{feedback}" + (f"\nIzoh: {explanation}" if explanation else "")
    await callback.message.answer(result_line)

    sess["index"] += 1
    await send_question(callback.bot, chat_id, user_id)


# Bepul xosting botni "uxlatib" qo'ymasligi uchun mini web-server
async def health_check(request: web.Request) -> web.Response:
    return web.Response(text="Bot 24/7 ishlayapti!")


async def start_web_server() -> None:
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def main() -> None:
    await start_web_server()
    bot = Bot(token=BOT_TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
