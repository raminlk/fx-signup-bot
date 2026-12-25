#!/usr/bin/env python3
"""Telegram front-end for the Firefox signup bot (pretty inline-button version)."""
import asyncio
import os

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    CopyTextButton,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

import fx_signup_bot as signup

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN") or open(os.path.join(HERE, "fx_bot_token.txt")).read().strip()
ACCOUNTS = os.path.join(HERE, "fx_bot_accounts.jsonl")

pending = {}            # chat_id -> asyncio.Future[str] (captcha answer)
job_lock = asyncio.Lock()


# ---------------------------------------------------------------- keyboards
def main_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🆕 ساخت حساب جدید", callback_data="new")],
        [
            InlineKeyboardButton("📊 وضعیت", callback_data="status"),
            InlineKeyboardButton("❓ راهنما", callback_data="help"),
        ],
    ])


def after_signup_kb(email: str, password: str):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📋 کپی ایمیل", copy_text=CopyTextButton(text=email)),
            InlineKeyboardButton("🔑 کپی رمز", copy_text=CopyTextButton(text=password)),
        ],
        [InlineKeyboardButton("🔁 ساخت یکی دیگه", callback_data="new")],
    ])


def back_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🆕 ساخت حساب جدید", callback_data="new")],
        [InlineKeyboardButton("🏠 منوی اصلی", callback_data="menu")],
    ])


# ------------------------------------------------------------------ helpers
def count_accounts() -> int:
    try:
        with open(ACCOUNTS) as f:
            return sum(1 for line in f if line.strip())
    except FileNotFoundError:
        return 0


WELCOME = (
    "🔐 <b>ربات ساخت حساب فایرفاکس</b>\n"
    "──────────────\n"
    "به‌صورت خودکار با ایمیل موقت\n"
    "حساب Mozilla می‌سازم و ایمیل و رمز\n"
    "رو بهت می‌دم.\n\n"
    "یکی از دکمه‌های زیر رو بزن 👇"
)


def help_text() -> str:
    return (
        "❓ <b>راهنما</b>\n"
        "──────────────\n"
        "• 🆕 <b>ساخت حساب جدید</b> — حساب تازه می‌سازه.\n"
        "• 📊 <b>وضعیت</b> — تعداد حساب‌ها و اینکه ربات آزاده یا مشغول.\n"
        "• 🔤 اگر کپچا ظاهر شد، عکسش رو می‌فرستم؛ فقط کد تصویر رو بفرست.\n"
        "• 📋 بعد از ساخت، با دکمه‌ها ایمیل و رمز رو کپی کن.\n\n"
        "دستورها: /new  /status  /help"
    )


def status_text() -> str:
    busy = "مشغول ⏳" if job_lock.locked() else "آماده 🟢"
    return (
        "📊 <b>وضعیت ربات</b>\n"
        "──────────────\n"
        "🟢 آنلاین\n"
        "⚙️ وضعیت: %s\n"
        "📁 حساب‌های ساخته‌شده: <b>%d</b>"
    ) % (busy, count_accounts())


# ------------------------------------------------------------------- flows
async def ask_captcha(chat_id, img_path, bot):
    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    pending[chat_id] = fut
    with open(img_path, "rb") as f:
        await bot.send_photo(
            chat_id, photo=f,
            caption="🔤 <b>کد تصویر بالا رو بفرست</b>",
            parse_mode=ParseMode.HTML,
        )
    print("[captcha] waiting for code in chat", chat_id, flush=True)
    try:
        return await asyncio.wait_for(fut, timeout=300)
    finally:
        pending.pop(chat_id, None)


async def make_account_flow(chat_id, bot, status_msg=None):
    loop = asyncio.get_running_loop()
    if status_msg is None:
        status_msg = await bot.send_message(chat_id, "⏳ در حال ساخت حساب فایرفاکس…")
    else:
        try:
            await status_msg.edit_text("⏳ در حال ساخت حساب فایرفاکس…")
        except Exception:
            pass

    def solver(img_path):
        fut = asyncio.run_coroutine_threadsafe(ask_captcha(chat_id, img_path, bot), loop)
        return fut.result(timeout=360)

    try:
        acct = await asyncio.to_thread(signup.make_account, None, True, solver, None)
    except Exception as e:
        import traceback
        traceback.print_exc()
        msg = str(e)
        print("[error]", chat_id, msg[:500], flush=True)
        if "RATE_LIMIT" in msg:
            err_text = (
                "⏳ <b>محدودیت روزانهٔ موزیلا</b>\n"
                "──────────────\n"
                "موزیلا گفته: «You have tried too many times.\n"
                "Please try again in a day.»\n\n"
                "یعنی از این IP تعداد زیادی تلاش شده و باید\n"
                "حدود یک روز صبر کنی."
            )
        else:
            err_text = "❌ <b>ساخت حساب نشد</b>\n<code>%s</code>" % msg[:300]
        await bot.send_message(
            chat_id, err_text,
            parse_mode=ParseMode.HTML,
            reply_markup=back_kb(),
        )
        return

    text = (
        "✅ <b>حساب ساخته شد!</b>\n"
        "──────────────\n"
        "📧 ایمیل:\n<code>%s</code>\n\n"
        "🔑 رمز:\n<code>%s</code>\n"
        "──────────────\n"
        "📦 صندوق ایمیل: <code>%s@maildrop.cc</code>"
    ) % (acct["email"], acct["password"], acct["mailbox"])
    print("[done]", chat_id, acct["email"], flush=True)
    await bot.send_message(
        chat_id, text,
        parse_mode=ParseMode.HTML,
        reply_markup=after_signup_kb(acct["email"], acct["password"]),
    )


# ----------------------------------------------------------------- handlers
def remember_chat(chat_id):
    try:
        with open(os.path.join(HERE, "fx_bot_chats.txt")) as f:
            known = {int(x) for x in f.read().split() if x.strip()}
    except FileNotFoundError:
        known = set()
    if chat_id not in known:
        with open(os.path.join(HERE, "fx_bot_chats.txt"), "a") as f:
            f.write("%d\n" % chat_id)
    print("[chat]", chat_id, flush=True)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    remember_chat(update.effective_chat.id)
    await context.bot.send_message(
        update.effective_chat.id,
        WELCOME,
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu(),
    )


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    chat_id = q.message.chat_id
    remember_chat(chat_id)
    data = q.data
    await q.answer()

    if data == "menu":
        await q.edit_message_text(WELCOME, parse_mode=ParseMode.HTML, reply_markup=main_menu())
    elif data == "help":
        await q.edit_message_text(help_text(), parse_mode=ParseMode.HTML, reply_markup=back_kb())
    elif data == "status":
        await q.edit_message_text(status_text(), parse_mode=ParseMode.HTML, reply_markup=back_kb())
    elif data == "new":
        if job_lock.locked():
            await q.answer("یکی در حال اجراست، کمی بعد امتحان کن.", show_alert=True)
            return
        async with job_lock:
            await make_account_flow(chat_id, context.bot, status_msg=q.message)


async def on_command_new(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if job_lock.locked():
        await context.bot.send_message(chat_id, "⏳ یکی در حال اجراست، کمی بعد امتحان کن.")
        return
    async with job_lock:
        await make_account_flow(chat_id, context.bot)


async def on_command_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await context.bot.send_message(
        update.effective_chat.id, status_text(),
        parse_mode=ParseMode.HTML, reply_markup=back_kb(),
    )


async def on_command_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await context.bot.send_message(
        update.effective_chat.id, help_text(),
        parse_mode=ParseMode.HTML, reply_markup=back_kb(),
    )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    remember_chat(chat_id)
    text = (update.message.text or "").strip()
    fut = pending.get(chat_id)
    print("[text]", chat_id, repr(text[:40]), "pending:", list(pending), flush=True)
    if fut is not None and not fut.done():
        fut.set_result(text)
        return
    if text.lower() in ("new", "بساز", "جدید"):
        await on_command_new(update, context)
    else:
        await context.bot.send_message(
            chat_id, "برای شروع از دکمه‌های پایین استفاده کن 👇",
            reply_markup=main_menu(),
        )


def build_app():
    app = Application.builder().token(TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("new", on_command_new))
    app.add_handler(CommandHandler("status", on_command_status))
    app.add_handler(CommandHandler("help", on_command_help))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    return app


async def run_webhook(app, port):
    """Serve Telegram webhook + /health on PORT (Render web service mode)."""
    from aiohttp import web

    base = (os.environ.get("WEBHOOK_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if not base:
        raise RuntimeError("WEBHOOK_URL / RENDER_EXTERNAL_URL is not set")
    hook_url = base + "/hook"

    await app.initialize()
    await app.bot.set_webhook(hook_url, allowed_updates=["message", "callback_query"], drop_pending_updates=True)
    await app.start()

    async def hook(request):
        data = await request.json()
        upd = Update.de_json(data, app.bot)
        asyncio.get_running_loop().create_task(app.process_update(upd))
        return web.Response(text="ok")

    async def health(request):
        return web.Response(text="ok")

    aio_app = web.Application()
    aio_app.router.add_post("/hook", hook)
    aio_app.router.add_get("/", health)
    aio_app.router.add_get("/health", health)
    runner = web.AppRunner(aio_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print("webhook server on port %d -> %s" % (port, hook_url), flush=True)

    async def keepalive():
        import aiohttp
        while True:
            await asyncio.sleep(240)
            try:
                async with aiohttp.ClientSession() as s:
                    async with s.get(base + "/health", timeout=20) as r:
                        print("keepalive", r.status, flush=True)
            except Exception as e:
                print("keepalive err", str(e)[:120], flush=True)

    asyncio.get_running_loop().create_task(keepalive())
    await asyncio.Event().wait()


def main():
    app = build_app()
    port = os.environ.get("PORT")
    if port:
        asyncio.run(run_webhook(app, int(port)))
        return
    print("telegram bot started (polling)", flush=True)
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()