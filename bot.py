import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)
from google import genai
from google.genai import types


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

SYSTEM_INSTRUCTION = (
   "سەن «مويسپىت بۆرە». كىملىكىڭ ياكى ئىسمىڭ سورالغاندا، ئۆزۈڭنى"
    " «مەن مويسپىت بۆرە» دەپ تونۇشتۇر. ئىشلەتكۈچى قايسى تىلدا سورىسا"
    " شۇ تىلدا راۋان ۋە ھۆرمەت بىلەن جاۋاب بەر."
)


# Zorunlu Kanal ve Grup (@kullaniciadi veya -100... chat_id)
REQUIRED_CHANNEL = os.getenv("REQUIRED_CHANNEL", "@senin_kanalin").strip()
REQUIRED_GROUP = os.getenv("REQUIRED_GROUP", "@senin_grubun").strip()

JOINED_STATUSES = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.OWNER,
}

# Aktif yapay zekâ oturumları: {(chat_id, user_id)}
active_ai_sessions: set[tuple[int, int]] = set()


async def is_user_member(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
  for chat_ref in (REQUIRED_CHANNEL, REQUIRED_GROUP):
    if not chat_ref:
      continue
    try:
      member = await context.bot.get_chat_member(
          chat_id=chat_ref, user_id=user_id
      )
      if member.status not in JOINED_STATUSES:
        return False
    except Exception:
      return False
  return True


def build_join_keyboard() -> InlineKeyboardMarkup:
  rows = []
  if REQUIRED_CHANNEL:
    if REQUIRED_CHANNEL.startswith("@"):
      rows.append([
          InlineKeyboardButton(
              "📢 قانالغا ئەزا بولۇش",
              url=f"https://t.me/{REQUIRED_CHANNEL.lstrip('@')}",
          )
      ])
  if REQUIRED_GROUP:
    if REQUIRED_GROUP.startswith("@"):
      rows.append([
          InlineKeyboardButton(
              "👥 گۇرۇپقا ئەزا بولۇش",
              url=f"https://t.me/{REQUIRED_GROUP.lstrip('@')}",
          )
      ])
  rows.append([
      InlineKeyboardButton(
          "✅ ئەزا بولدۇم، قايتا تەكشۈرۈش", callback_data="check_membership"
      )
  ])
  return InlineKeyboardMarkup(rows)


def get_menu_keyboard() -> InlineKeyboardMarkup:
  keyboard = [
      [
          InlineKeyboardButton("گورووپتا سۆھبەت", callback_data="ai_start"),
          InlineKeyboardButton("خوسۇسىي سۆھبەت", callback_data="ai_private"),
      ],
      [
          InlineKeyboardButton(
              "سۆھبەتنى ئاخىرلاشتۇرۇش", callback_data="ai_stop"
          ),
      ],
  ]
  return InlineKeyboardMarkup(keyboard)


async def start_cmd(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
  if not update.message:
    return

  chat_id = update.effective_chat.id
  user_id = update.effective_user.id

  if not await is_user_member(context, user_id):
    await update.message.reply_text(
        "مەن بىلەن سۆھبەتلىشىش ئۈچۈن ئالدى بىلەن قانىلىمىز ۋە"
        " گۇرۇپپىمىزغا ئەزا بولۇڭ:",
        reply_markup=build_join_keyboard(),
    )
    return

  # Özel sohbette doğrudan oturum açalım, grupta butona basıldığında açalım
  if update.effective_chat.type == "private":
    active_ai_sessions.add((chat_id, user_id))

  await update.message.reply_text(
      "ئەسسالامۇ ئەلەيكۇم! سۆھبەتنى باشلاش ئۈچۈن تۆۋەندىكى تۈگمىلەرنى"
      " تاللاڭ.",
      reply_markup=get_menu_keyboard(),
  )


async def button_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
  query = update.callback_query
  if not query or not query.message:
    return

  chat_id = query.message.chat.id
  user_id = query.from_user.id
  key = (chat_id, user_id)

  if query.data == "check_membership":
    if await is_user_member(context, user_id):
      await query.answer("ئەزا بولۇشىڭىز دەلىللەندى!")
      if query.message.chat.type == "private":
        active_ai_sessions.add(key)
      await query.edit_message_text(
          "رەھمەت! ئەزا بولۇشىڭىز دەلىللەندى، ئەمدى سۆھبەتنى باشلىيالايسىز.",
          reply_markup=get_menu_keyboard(),
      )
    else:
      await query.answer(
          "تېخى قانال ۋە گۇرۇپپىنىڭ ھەر ئىككىسىگە ئەزا بولمىدىڭىز.",
          show_alert=True,
      )
    return

  await query.answer()

  if not await is_user_member(context, user_id):
    await query.message.reply_text(
        "مەن بىلەن سۆھبەتلىشىش ئۈچۈن ئالدى بىلەن قانىلىمىز ۋە"
        " گۇرۇپپىمىزغا ئەزا بولۇڭ:",
        reply_markup=build_join_keyboard(),
    )
    return

  if query.data in ("ai_start", "ai_private"):
    active_ai_sessions.add(key)
    await query.edit_message_text(
        " سۆھبەت باشلاندى. سوئالىڭىزنى يېزىڭ:",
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

  if not await is_user_member(context, user.id):
    await update.message.reply_text(
        "مەن بىلەن سۆھبەتلىشىش ئۈچۈن ئالدى بىلەن قانىلىمىز ۋە"
        " گۇرۇپپىمىزغا ئەزا بولۇڭ:",
        reply_markup=build_join_keyboard(),
    )
    return

  if not client:
    await update.message.reply_text(
        "GEMINI_API_KEY تېپىلمىدى. ئاچقۇچنى تەڭشەپ قايتا سىناڭ.",
        reply_markup=get_menu_keyboard(),
    )
    return

  try:
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=text,
         config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
        ),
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
        "، سەل تۇرۇپ قايتا سىناپ بېقىڭ.",
        reply_markup=get_menu_keyboard(),
    )


async def hosgeldin(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
  if not update.message or not update.message.new_chat_members:
    return

  for member in update.message.new_chat_members:
    if member.is_bot:
      continue
    await update.message.reply_text(
        f" ئەسسەلامۇ ئەلەيكۇم قەلب خىتابى سىرداشلار توپىغا خۇش كەپسىز، مەن بۇ توپنىڭ سۈننى ئەقىل ياردەمچىسى مويسىپىت بۆرە، {member.first_name}!",
        reply_markup=get_menu_keyboard(),
    )


def main() -> None:
  bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
  if not bot_token:
    raise ValueError("TELEGRAM_BOT_TOKEN ayarlanmamış!")

  app = ApplicationBuilder().token(bot_token).build()

  app.add_handler(CommandHandler("start", start_cmd))
  app.add_handler(CallbackQueryHandler(button_handler))
  app.add_handler(
      MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, hosgeldin)
  )
  app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, cevap))
  start_health_server()
  print("Bot çalışıyor...")
  app.run_polling()


if __name__ == "__main__":
  main()