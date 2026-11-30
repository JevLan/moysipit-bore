import os
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)
from google import genai
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class HealthHandler(BaseHTTPRequestHandler):

  def do_GET(self):
    self.send_response(200)
    self.end_headers()
    self.wfile.write(b"OK")

  def log_message(self, format, *args):
    pass


def start_health_server():
  port = int(os.environ.get("PORT", 10000))
  server = HTTPServer(("0.0.0.0", port), HealthHandler)
  threading.Thread(target=server.serve_forever, daemon=True).start()

# 1. API Anahtarı ve Gemini İstemcisi
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# Aktif yapay zekâ oturumları: {(chat_id, user_id)}
active_ai_sessions: set[tuple[int, int]] = set()


def get_menu_keyboard() -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("گورووپتا سۆھبەت", callback_data="ai_start"),
            InlineKeyboardButton("خوسۇسىي سۆھبەت", callback_data="ai_private"),
        ],
        [
            InlineKeyboardButton("سۆھبەتنى بىتۈرۈش", callback_data="ai_stop"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return

    chat_id = update.effective_chat.id
    user_id = update.effective_user.id

    # Özel sohbette doğrudan oturum açalım, grupta butona basıldığında açalım
    if update.effective_chat.type == "private":
        active_ai_sessions.add((chat_id, user_id))

    await update.message.reply_text(
        "ئەسسالامۇ ئەلەيكۇم! سۆھبەتنى باشلاش ئۈچۈن تۆۋەندىكى تۈگمىلەرنى تاللاڭ.",
        reply_markup=get_menu_keyboard(),
    )


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.message:
        return

    await query.answer()
    chat_id = query.message.chat.id
    user_id = query.from_user.id
    key = (chat_id, user_id)

    if query.data in ("ai_start", "ai_private"):
        active_ai_sessions.add(key)
        await query.edit_message_text(
            "سۈنئىي ئەقىل سۆھبىتى باشلاندى. سوئالىڭىزنى يېزىڭ:",
            reply_markup=get_menu_keyboard(),
        )
    elif query.data == "ai_stop":
        active_ai_sessions.discard(key)
        await query.edit_message_text(
            "سۆھبەت ئاخىرلاشتى.",
            reply_markup=get_menu_keyboard(),
        )


async def cevap(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return

    chat = update.effective_chat
    user = update.effective_user
    key = (chat.id, user.id)

    # Özel sohbette otomatik aktif sayalım; grupta oturum açılmışsa yanıt verelim
    if chat.type != "private" and key not in active_ai_sessions:
        return

    text = update.message.text.strip()
    if not text:
        return

    if not client:
        await update.message.reply_text(
            "GEMINI_API_KEY تېپىلمىدى. ئاچقۇچنى تەڭشەپ قايتا سىناڭ.",
            reply_markup=get_menu_keyboard(),
        )
        return

    try:
        response = client.models.generate_content(
            model="gemini-3.8-flash",
            contents=text,
        )
        reply = (response.text or "").strip()
        if not reply:
            reply = "جاۋاب چىقمىدى، سەل تۇرۇپ قايتا سىناپ بېقىڭ."

        await update.message.reply_text(
            reply,
            reply_markup=get_menu_keyboard(),
        )
    except Exception as e:
        print("GEMINI HATASI:", repr(e))
        await update.message.reply_text(
            "سېستىمىغا ئۇلىنالمىدىم، سەل تۇرۇپ قايتا سىناپ بېقىڭ.",
            reply_markup=get_menu_keyboard(),
        )


async def hosgeldin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.new_chat_members:
        return

    for member in update.message.new_chat_members:
        if member.is_bot:
            continue
        await update.message.reply_text(
            f"خۇش كەپسىز، {member.first_name}!",
            reply_markup=get_menu_keyboard(),
        )


def main() -> None:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise ValueError("TELEGRAM_BOT_TOKEN ayarlanmamış!")

    app = ApplicationBuilder().token(bot_token).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, hosgeldin))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, cevap))
    start_health_server()
    print("Bot çalışıyor...")
    app.run_polling()


if __name__ == "__main__":
    main()