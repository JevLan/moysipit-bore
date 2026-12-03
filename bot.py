import asyncio
from collections import defaultdict, deque
import logging
import os
from google import genai
from google.genai import types
import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus
from telegram.error import BadRequest, NetworkError, RetryAfter, TelegramError
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# 1. Ortam Değişkenleri ve İstemciler
BOT_TOKEN = (
    os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN") or ""
).strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

# 2. Yedek: Groq
GROQ_API_KEY = (
    os.getenv("GROQ_API_KEY") or os.getenv("GROQ_API_TOKEN") or ""
).strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
GROQ_BASE_URL = (
    os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
    .strip()
    .rstrip("/")
)

# 3. Yedek: Sonradan eklenecek üçüncü ücretsiz sağlayıcı (OpenAI uyumlu)
FALLBACK_API_KEY = (
    os.getenv("FALLBACK_API_KEY") or os.getenv("THIRD_AI_API_KEY") or ""
).strip()
FALLBACK_MODEL = os.getenv("FALLBACK_MODEL", "").strip()
FALLBACK_BASE_URL = os.getenv("FALLBACK_BASE_URL", "").strip().rstrip("/")

RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "telegram-webhook").strip("/")

# Başkalarının bota yazdığı mesajların iletileceği senin sayısal Telegram ID'n
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
ADMIN_ID = int(ADMIN_ID_RAW) if ADMIN_ID_RAW.isdigit() else None

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

SYSTEM_INSTRUCTION = (
    "سەن «مويسپىت بۆرە» (ياكى مويسىپىت بۆرە) دەپ ئاتىلىدىغان سۈنئىي ئەقىل ياردەمچىسى. "
    "كىملىكىڭ ياكى ئىسمىڭ سورالغاندا، ئۆزۈڭنى ھەمىشە «مەن مويسپىت بۆرە» دەپ تونۇشتۇر. "
    "ئىشلەتكۈچى قايسى تىلدا سورىسا، شۇ تىلدا راۋان، ئەدەپلىك ۋە ھۆرمەت بىلەن جاۋاب بەر. "
    "ئۇيغۇرلارنىڭ ۋەتىنى، يۇرتى ياكى جۇغراپىيەسى توغرىسىدا سورالسا ياكى تىلغا ئېلىنسا، «شىنجاڭ» دېگەن سۆزنى ھەرگىز ئىشلەتمە؛ "
    "چوقۇم «شەرقىي تۈركىستان» ياكى «ئۇيغۇرىستان» دەپ جاۋاب بەر. "
    "ئەگەر ئۇيغۇرچە سورالسا، مۇنۇ ئىملا ۋە يېزىش قائىدىلىرىگە قاتتىق رىئايە قىل:\n"
    "1. ھەرپلەرنىڭ ئۈزۈلۈپ، ئايرىم-ئايرىم بولۇپ قېلىشىدىن ساقلان. سۆزلەرنى تولۇق ۋە توغرا ئۇلاپ ياز.\n"
    "2. سۆز ئوتتۇرىسىغا ئارتۇقچە بەلگە، چېكىت، ناتونۇش خەت ياكى لاتىن ھەرپلىرىنى ئارىلاشتۇرما.\n"
    "3. ئۇيغۇرچە جۈملە قۇرۇلمىسىنى تولۇق ۋە تەبىئىي قىل، چالا، بۇزۇق ياكى ئارىلاشما يېزىقتىن مۇتلەق ساقلان.\n"
    "4. جۈملە ئاخىرىدىكى سۆزلەرگە ۋە ھەرپلەرنىڭ ئۇلىنىشىغا ئالاھىدە دىققەت قىل، يېزىقنى ئۆلچەملىك ئۇيغۇر ئەدەبىي تىلىدا ياز.\n"
    "5. ئەگەر سەندىن دىينى نىر مەسىلە ياكى ئايەت ھەدىس ھەققىدە سۇئال سورىسا قەتئىي ئۆزپىكىرىڭنى بايان قىلما، يەنى كىتاپتا ھەدىستە نىمە بولسا شۇنى بايان قىلىپ بەر، ئايەت ھەدىسلەرنى ئەرەپچىسى بىلەن قوشۇپ يوللاپ بەر "
)

# Zorunlu Kanal (@kullaniciadi veya -100... chat_id) ve Devre Dışı Grup Kontrolü
REQUIRED_CHANNEL = os.getenv("REQUIRED_CHANNEL", "@senin_kanalin").strip()
REQUIRED_GROUP = os.getenv("REQUIRED_GROUP", "@senin_grubun").strip()
REQUIRE_GROUP_MEMBERSHIP = False

JOINED_STATUSES = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.OWNER,
}

# Aktif yapay zekâ oturumları: {(chat_id, user_id)}
active_ai_sessions: set[tuple[int, int]] = set()

# Geçici RAM konuşma geçmişi (veritabanı/disk yok): {(chat_id, user_id): deque}
MAX_HISTORY_MESSAGES = 10
chat_history: dict[tuple[int, int], deque[tuple[str, str]]] = defaultdict(
    lambda: deque(maxlen=MAX_HISTORY_MESSAGES)
)


def append_history(key: tuple[int, int], role: str, text: str) -> None:
  """role: 'user' veya 'assistant'. Sadece RAM'de son MAX_HISTORY_MESSAGES mesajı tutar."""
  if not text:
    return
  normalized_role = "assistant" if role in ("assistant", "model") else "user"
  chat_history[key].append((normalized_role, text))


def clear_history(key: tuple[int, int]) -> None:
  chat_history.pop(key, None)


def build_gemini_contents(
    key: tuple[int, int], current_user_text: str
) -> list[types.Content]:
  contents: list[types.Content] = []
  for role, msg_text in chat_history[key]:
    gemini_role = "model" if role == "assistant" else "user"
    contents.append(
        types.Content(
            role=gemini_role,
            parts=[types.Part.from_text(text=msg_text)],
        )
    )
  contents.append(
      types.Content(
          role="user",
          parts=[types.Part.from_text(text=current_user_text)],
      )
  )
  return contents


def build_chat_messages(
    key: tuple[int, int], current_user_text: str
) -> list[dict[str, str]]:
  messages: list[dict[str, str]] = [
      {"role": "system", "content": SYSTEM_INSTRUCTION}
  ]
  for role, msg_text in chat_history[key]:
    messages.append({"role": role, "content": msg_text})
  messages.append({"role": "user", "content": current_user_text})
  return messages


async def call_openai_compatible(
    *,
    base_url: str,
    api_key: str,
    model: str,
    key: tuple[int, int],
    current_user_text: str,
) -> str:
  endpoint = f"{base_url}/chat/completions"
  payload = {
      "model": model,
      "messages": build_chat_messages(key, current_user_text),
      "temperature": 0.7,
  }
  headers = {
      "Authorization": f"Bearer {api_key}",
      "Content-Type": "application/json",
  }

  async with httpx.AsyncClient(timeout=30.0) as http_client:
    resp = await http_client.post(endpoint, headers=headers, json=payload)
    resp.raise_for_status()
    data = resp.json()

  choices = data.get("choices") or []
  if not choices:
    return ""
  message = choices[0].get("message") or {}
  return (message.get("content") or "").strip()


async def generate_ai_reply(
    key: tuple[int, int], current_user_text: str
) -> str:
  """1. Gemini -> 2. Groq -> 3. Üçüncü yedek sağlayıcı sırasıyla yanıt üretir."""
  errors: list[tuple[str, Exception]] = []

  # 1. Sağlayıcı: Gemini
  if client:
    try:
      response = client.models.generate_content(
          model="gemini-3.5-flash-lite",
          contents=build_gemini_contents(key, current_user_text),
          config=types.GenerateContentConfig(
              system_instruction=SYSTEM_INSTRUCTION,
          ),
      )
      reply = (response.text or "").strip()
      if reply:
        return reply
      logger.warning("GEMINI boş yanıt döndü, sonraki sağlayıcıya geçiliyor.")
    except Exception as exc:
      errors.append(("GEMINI", exc))
      logger.warning("GEMINI HATASI (Groq'a geçiliyor): %r", exc)

  # 2. Sağlayıcı: Groq
  if GROQ_API_KEY and GROQ_MODEL:
    try:
      groq_reply = await call_openai_compatible(
          base_url=GROQ_BASE_URL,
          api_key=GROQ_API_KEY,
          model=GROQ_MODEL,
          key=key,
          current_user_text=current_user_text,
      )
      if groq_reply:
        return groq_reply
      logger.warning(
          "GROQ boş yanıt döndü, üçüncü sağlayıcıya geçiliyor."
      )
    except Exception as exc:
      errors.append(("GROQ", exc))
      logger.warning(
          "GROQ HATASI (3. sağlayıcıya geçiliyor): %r", exc
      )

  # 3. Sağlayıcı: Sonradan eklenecek üçüncü ücretsiz AI
  if FALLBACK_API_KEY and FALLBACK_BASE_URL and FALLBACK_MODEL:
    try:
      third_reply = await call_openai_compatible(
          base_url=FALLBACK_BASE_URL,
          api_key=FALLBACK_API_KEY,
          model=FALLBACK_MODEL,
          key=key,
          current_user_text=current_user_text,
      )
      if third_reply:
        return third_reply
      logger.warning("3. SAĞLAYICI boş yanıt döndü.")
    except Exception as exc:
      errors.append(("THIRD_PROVIDER", exc))
      logger.error("3. SAĞLAYICI HATASI: %r", exc)

  if errors:
    raise errors[-1][1]

  return ""


async def notify_admin(
    update: Update, context: ContextTypes.DEFAULT_TYPE, event_type: str = "Mesaj"
) -> None:
  """Başkalarının bota gönderdiği mesajları ve etkileşimleri ADMIN_ID'ye iletir."""
  if not ADMIN_ID or not update.effective_message:
    return

  user = update.effective_user
  chat = update.effective_chat
  msg = update.effective_message

  # Kendi mesajlarını tekrar sana göndermesin
  if user and user.id == ADMIN_ID:
    return

  user_name = user.full_name if user else "Bilinmeyen Kullanıcı"
  username = f"@{user.username}" if (user and user.username) else "Yok"
  user_id = user.id if user else "Bilinmiyor"
  chat_title = (
      chat.title
      if (chat and chat.title)
      else f"Özel Sohbet ({chat.type if chat else 'bilinmiyor'})"
  )
  content = msg.text or msg.caption or "[Metinsiz mesaj / medya]"

  report = (
      f"📩 Yeni Bot Etkileşimi ({event_type})\n"
      f"• Ad Soyad: {user_name}\n"
      f"• Kullanıcı Adı: {username}\n"
      f"• User ID: {user_id}\n"
      f"• Sohbet: {chat_title}\n"
      f"• İçerik: {content}"
  )

  try:
    await context.bot.send_message(
        chat_id=ADMIN_ID,
        text=report,
    )
  except Exception as exc:
    logger.warning("Mesaj admine iletilemedi: %s", exc)


async def is_user_member(
    context: ContextTypes.DEFAULT_TYPE, user_id: int
) -> bool:
  required_chats = [REQUIRED_CHANNEL]
  if REQUIRE_GROUP_MEMBERSHIP and REQUIRED_GROUP:
    required_chats.append(REQUIRED_GROUP)

  for chat_ref in required_chats:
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
  if REQUIRED_CHANNEL and REQUIRED_CHANNEL.startswith("@"):
    rows.append([
        InlineKeyboardButton(
            "📢 قانالغا ئەزا بولۇش",
            url=f"https://t.me/{REQUIRED_CHANNEL.lstrip('@')}",
        )
    ])
  if REQUIRE_GROUP_MEMBERSHIP and REQUIRED_GROUP and REQUIRED_GROUP.startswith("@"):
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


async def clear_old_buttons(query) -> None:
  """Önceki cevabı silmeden yalnızca altındaki butonları kaldırır."""
  try:
    await query.edit_message_reply_markup(reply_markup=None)
  except TelegramError:
    pass


async def start_cmd(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
  if not update.message:
    return

  await notify_admin(update, context, event_type="/start")

  chat_id = update.effective_chat.id
  user_id = update.effective_user.id

  if not await is_user_member(context, user_id):
    await update.message.reply_text(
        "مەن بىلەن سۆھبەتلىشىش ئۈچۈن ئالدى بىلەن قانىلىمىزغا ئەزا بولۇڭ:",
        reply_markup=build_join_keyboard(),
    )
    return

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
      await clear_old_buttons(query)
      await query.message.reply_text(
          "رەھمەت! ئەزا بولۇشىڭىز دەلىللەندى، ئەمدى سۆھبەتنى باشلىيالايسىز.",
          reply_markup=get_menu_keyboard(),
      )
    else:
      await query.answer(
          "تېخى قانالغا ئەزا بولمىدىڭىز.",
          show_alert=True,
      )
    return

  await query.answer()

  if not await is_user_member(context, user_id):
    await query.message.reply_text(
        "مەن بىلەن سۆھبەتلىشىش ئۈچۈن ئالدى بىلەن قانىلىمىزغا ئەزا بولۇڭ:",
        reply_markup=build_join_keyboard(),
    )
    return

  if query.data in ("ai_start", "ai_private"):
    active_ai_sessions.add(key)
    await clear_old_buttons(query)
    await query.message.reply_text(
        " سۆھبەت باشلاندى. سوئالىڭىزنى يېزىڭ:",
        reply_markup=get_menu_keyboard(),
    )
  elif query.data == "ai_stop":
    active_ai_sessions.discard(key)
    clear_history(key)
    await clear_old_buttons(query)
    # Önceki mesajın metnine dokunmadan altta yeni mesaj olarak gönderir
    await query.message.reply_text(
        "سۆھبەت ئاخىرلاشتى.",
        reply_markup=get_menu_keyboard(),
    )


async def cevap(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
  if not update.message or not update.message.text:
    return

  chat = update.effective_chat
  user = update.effective_user
  key = (chat.id, user.id)

  # Özel sohbette otomatik aktif; grupta oturum açılmışsa yanıt ver
  if chat.type != "private" and key not in active_ai_sessions:
    return

  text = update.message.text.strip()
  if not text:
    return

  # Gelen kullanıcı mesajını sana ilet
  await notify_admin(update, context, event_type="Sohbet")

  if not await is_user_member(context, user.id):
    await update.message.reply_text(
        "مەن بىلەن سۆھبەتلىشىش ئۈچۈن ئالدى بىلەن قانىلىمىزغا ئەزا بولۇڭ:",
        reply_markup=build_join_keyboard(),
    )
    return

  if not client and not GROQ_API_KEY and not FALLBACK_API_KEY:
    await update.message.reply_text(
        "GEMINI_API_KEY تېپىلمىدى. ئاچقۇچنى تەڭشەپ قايتا سىناڭ.",
        reply_markup=get_menu_keyboard(),
    )
    return

  try:
    reply = await generate_ai_reply(key, text)
    if not reply:
      reply = "جاۋاب چىقمىدى، سەل تۇرۇپ قايتا سىناپ بېقىڭ."
    else:
      append_history(key, "user", text)
      append_history(key, "assistant", reply)

    await update.message.reply_text(
        reply,
        reply_markup=get_menu_keyboard(),
    )
  except Exception as exc:
    logger.error("AI YANIT HATASI: %r", exc)
    await update.message.reply_text(
        "سەل تۇرۇپ قايتا سىناپ بېقىڭ.",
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
        f"  {member.first_name}!ئەسسەلامۇ ئەلەيكۇم "
        "  خۇش كەپسىز، "
        " ",
        reply_markup=get_menu_keyboard(),
    )


async def setup_webhook_with_retry(
    application, url: str, retries: int = 5, delay: float = 3.0
) -> None:
  """Geçici DNS/ağ ve flood hatalarında uygulamayı çökertmeden webhook kaydını tekrar dener."""
  for attempt in range(1, retries + 1):
    try:
      await application.bot.set_webhook(url=url, drop_pending_updates=True)
      logger.info("Webhook başarıyla kaydedildi: %s", url)
      return
    except RetryAfter as exc:
      wait_time = float(getattr(exc, "retry_after", delay * attempt)) + 1.0
      logger.warning(
          "Webhook flood sınırı (%s/%s): %s sn bekleniyor...",
          attempt,
          retries,
          wait_time,
      )
      if attempt < retries:
        await asyncio.sleep(wait_time)
    except (NetworkError, BadRequest) as exc:
      logger.warning(
          "Webhook deneme %s/%s başarısız: %r", attempt, retries, exc
      )
      if attempt < retries:
        await asyncio.sleep(delay * attempt)

  logger.error(
      "Tüm webhook denemeleri başarısız oldu; servis ayakta tutuluyor."
  )


def main() -> None:
  if not BOT_TOKEN:
    raise RuntimeError("TELEGRAM_BOT_TOKEN veya BOT_TOKEN ayarlanmamış!")
  if not RENDER_URL:
    raise RuntimeError(
        "RENDER_EXTERNAL_URL ayarlanmamış! Render Web Service kullandığından"
        " emin ol."
    )

  webhook_url = f"{RENDER_URL}/{WEBHOOK_PATH}"

  async def on_post_init(application) -> None:
    await setup_webhook_with_retry(application, webhook_url)

  app = (
      ApplicationBuilder()
      .token(BOT_TOKEN)
      .post_init(on_post_init)
      .build()
  )

  app.add_handler(CommandHandler("start", start_cmd))
  app.add_handler(CallbackQueryHandler(button_handler))
  app.add_handler(
      MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, hosgeldin)
  )
  app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, cevap))

  logger.info("Webhook başlatılıyor: %s", webhook_url)

  app.run_webhook(
      listen="0.0.0.0",
      port=PORT,
      url_path=WEBHOOK_PATH,
  )


if __name__ == "__main__":
  main()