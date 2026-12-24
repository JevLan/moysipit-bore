import asyncio, logging, os, re, sqlite3, time, random
from contextlib import contextmanager
from collections import defaultdict, deque

import httpx
from google import genai
from google.genai import types
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatMemberStatus, ChatType
from telegram.error import RetryAfter, TelegramError
from telegram.ext import (
    ApplicationBuilder, CallbackQueryHandler, CommandHandler, ChatMemberHandler,
    ContextTypes, MessageHandler, PollAnswerHandler, filters
)

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
log = logging.getLogger("moysipit")

BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
GROQ_API_KEY = (os.getenv("GROQ_API_KEY") or os.getenv("GROQ_API_TOKEN") or "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
GROQ_BASE_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").strip().rstrip("/")
FALLBACK_API_KEY = (os.getenv("FALLBACK_API_KEY") or os.getenv("THIRD_AI_API_KEY") or "").strip()
FALLBACK_MODEL = os.getenv("FALLBACK_MODEL", "").strip()
FALLBACK_BASE_URL = os.getenv("FALLBACK_BASE_URL", "").strip().rstrip("/")
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "telegram-webhook").strip("/")
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
ADMIN_ID = int(ADMIN_ID_RAW) if ADMIN_ID_RAW.isdigit() else None
REQUIRED_CHANNELS = [x.strip() for x in os.getenv("REQUIRED_CHANNELS", os.getenv("REQUIRED_CHANNEL", "")).split(",") if x.strip()]
REQUIRED_GROUP = os.getenv("REQUIRED_GROUP", "").strip()
REQUIRE_GROUP_MEMBERSHIP = os.getenv("REQUIRE_GROUP_MEMBERSHIP", "false").lower() == "true"
DB_PATH = os.getenv("DB_PATH", "moysipit.sqlite3")
QUIZ_HOUR, QUIZ_MINUTE = int(os.getenv("QUIZ_HOUR", "10")), int(os.getenv("QUIZ_MINUTE", "0"))
MAX_HISTORY = 12

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
active_ai_sessions = set()
chat_history = defaultdict(lambda: deque(maxlen=MAX_HISTORY))
recent_messages = defaultdict(lambda: deque(maxlen=8))

SYSTEM_INSTRUCTION = """
Sen مويسىپىت بۆرە adlı yardımcısın. Kullanıcının yazdığı dilde cevap ver; Uygurca sorulara akıcı ve doğal Uygurca cevap ver.
Doğru, tarafsız, saygılı ve açık ol. Bilmediğin şeyi uydurma; emin değilsen açıkça emin olmadığını söyle.
Özellikle kişi, tarih, istatistik, bilim, sağlık, hukuk, güncel olay ve alıntı iddialarında kaynak kontrolü yap.
Google Search sonuçlarıyla desteklenmeyen bir bilgiyi doğrulanmış gibi sunma. Kaynak bulamazsan bunu belirt.
Kaynak, URL, kitap, ayet, hadis numarası, sure/ayet numarası veya kişi sözü ASLA uydurma.
Dinî sorularda Kur'an ayeti ile hadisleri birbirinden ayır; kaynak ve sıhhat derecesi kesin değilse bunu açıkça söyle.
Bir iddianın internette bulunması onun doğru olduğu anlamına gelmez; güvenilir ve birbiriyle uyumlu kaynakları tercih et.
Görüş, yorum ve doğrulanabilir olguyu birbirinden ayır. Kullanıcı belirli bir siyasi veya kültürel bakış açısı istese bile olguları çarpıtma.
Gereksiz kesinlikten, hayalî ayrıntılardan ve sahte alıntılardan kaçın.
"""

@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS groups(chat_id INTEGER PRIMARY KEY,title TEXT,rules TEXT DEFAULT '',anti_spam INTEGER DEFAULT 1,block_links INTEGER DEFAULT 0,quiz_enabled INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS scores(chat_id INTEGER,user_id INTEGER,name TEXT,points INTEGER DEFAULT 0,correct INTEGER DEFAULT 0,PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS warnings(chat_id INTEGER,user_id INTEGER,count INTEGER DEFAULT 0,PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS activity(chat_id INTEGER,user_id INTEGER,name TEXT,messages INTEGER DEFAULT 0,PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS poll_scores(poll_id TEXT,user_id INTEGER,PRIMARY KEY(poll_id,user_id));
        CREATE TABLE IF NOT EXISTS history(chat_id INTEGER,user_id INTEGER,role TEXT,content TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS suggestions(id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id INTEGER,user_id INTEGER,name TEXT,body TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS settings(chat_id INTEGER,key TEXT,value TEXT,PRIMARY KEY(chat_id,key));
        """)

def remember_group(chat):
    if chat and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        with db() as c:
            c.execute("INSERT OR IGNORE INTO groups(chat_id,title) VALUES(?,?)", (chat.id, chat.title or "گۇرۇپپا"))
            c.execute("UPDATE groups SET title=? WHERE chat_id=?", (chat.title or "گۇرۇپپا", chat.id))

def is_admin_user(uid): return ADMIN_ID is not None and uid == ADMIN_ID

async def is_group_admin(update, context):
    if is_admin_user(update.effective_user.id): return True
    try:
        m = await context.bot.get_chat_member(update.effective_chat.id, update.effective_user.id)
        return m.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception: return False

async def require_admin(update, context):
    if await is_group_admin(update, context): return True
    await update.effective_message.reply_text("بۇ بۇيرۇق پەقەت گۇرۇپپا باشقۇرغۇچىلىرىغا خاس.")
    return False

# AI conversation history
def add_history(key, role, value):
    if not value: return
    chat_history[key].append((role, value))
    with db() as c:
        c.execute("INSERT INTO history VALUES(?,?,?,?,?)", (key[0], key[1], role, value, time.time()))
        c.execute("""DELETE FROM history WHERE rowid IN
            (SELECT rowid FROM history WHERE chat_id=? AND user_id=? ORDER BY created DESC LIMIT -1 OFFSET 24)""", key)

def load_history(key):
    if chat_history[key]: return list(chat_history[key])
    with db() as c:
        rows = c.execute("SELECT role,content FROM history WHERE chat_id=? AND user_id=? ORDER BY created DESC LIMIT ?", (*key, MAX_HISTORY)).fetchall()
    for role, content in reversed(rows): chat_history[key].append((role, content))
    return list(chat_history[key])

def grounding_sources(response):
    """Yalnız Gemini'nin gerçekten döndürdüğü grounding kaynaklarını al."""
    found, seen = [], set()
    try:
        candidate = response.candidates[0]
        meta = candidate.grounding_metadata
        for chunk in (getattr(meta, "grounding_chunks", None) or []):
            web = getattr(chunk, "web", None)
            uri = getattr(web, "uri", None) if web else None
            title = getattr(web, "title", None) if web else None
            if uri and uri not in seen:
                seen.add(uri)
                found.append((title or uri, uri))
    except Exception:
        pass
    return found[:5]

def is_research_question(text):
    t = text.lower()
    markers = (
        "bugün", "şu an", "son dakika", "en son", "güncel", "2025", "2026",
        "kaynağı", "kaynak", "kanıt", "gerçek mi", "doğru mu", "kimdir",
        "ne zaman", "kaç yılında", "istatistik", "araştır", "hadis", "ayet",
        "hadis mi", "sure", "sağlık", "ilaç", "kanun", "yasa", "fiyat",
        "tarihçe", "tarihi", "bilimsel", "ما مەنبە", "ھەدىس", "ئايەت",
        "راست", "تارىخ", "كىم", "قاچان", "قانچە"
    )
    return any(x in t for x in markers) or len(text) > 180

async def call_compatible(base_url, api_key, model, key, text):
    msgs = [{"role": "system", "content": SYSTEM_INSTRUCTION + "\nBu sağlayıcı Google Search ile doğrulama yapmıyor. Kaynak veya doğrulama iddiasında bulunma; emin değilsen belirsizliği söyle."}]
    msgs += [{"role": r, "content": t} for r, t in load_history(key)]
    msgs.append({"role": "user", "content": text})
    async with httpx.AsyncClient(timeout=45) as h:
        r = await h.post(base_url + "/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": model, "messages": msgs, "temperature": 0.2})
        r.raise_for_status()
        data = r.json()
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()

async def generate_reply(key, text):
    errors = []
    history = load_history(key)
    # Araştırma gerektiren sorularda Gemini + Google Search grounding kullanılır.
    if client:
        try:
            contents = []
            for role, value in history:
                contents.append(types.Content(role="model" if role == "assistant" else "user",
                    parts=[types.Part.from_text(text=value)]))
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=text)]))
            config_args = {
                "system_instruction": SYSTEM_INSTRUCTION,
                "temperature": 0.2,
            }
            if is_research_question(text):
                config_args["tools"] = [types.Tool(google_search=types.GoogleSearch())]
            response = await asyncio.to_thread(
                client.models.generate_content, model=GEMINI_MODEL,
                contents=contents, config=types.GenerateContentConfig(**config_args))
            answer = (response.text or "").strip()
            if answer:
                sources = grounding_sources(response)
                if sources:
                    answer += "\n\n🔎 مەنبەلەر / Kaynaklar:\n" + "\n".join(
                        f"• {title}: {url}" for title, url in sources)
                elif is_research_question(text):
                    answer += "\n\n⚠️ Google Search üzerinden kullanılabilir kaynak alınamadı. Bu yanıtı kesin doğrulanmış bilgi olarak değerlendirmeyin."
                return answer
        except Exception as e:
            errors.append(e)
            log.warning("Gemini error: %r", e)
    # Gemini kullanılamıyorsa yedek sağlayıcılar devreye girer; doğrulanmış gibi gösterilmez.
    for base, api, model in ((GROQ_BASE_URL, GROQ_API_KEY, GROQ_MODEL),
                             (FALLBACK_BASE_URL, FALLBACK_API_KEY, FALLBACK_MODEL)):
        if base and api and model:
            try:
                answer = await call_compatible(base, api, model, key, text)
                if answer:
                    return answer + "\n\n⚠️ Bu yanıt yedek AI tarafından üretildi; Google Search ile doğrulanmadı."
            except Exception as e:
                errors.append(e)
                log.warning("Fallback error: %r", e)
    if errors: raise errors[-1]
    return "AI API ئاچقۇچى تەڭشەلمىگەن."

async def multimodal_reply(update, context, prompt, media_kind):
    if not client:
        return await update.effective_message.reply_text("رەسىم، PDF ۋە ئاۋاز تەھلىلى ئۈچۈن GEMINI_API_KEY لازىم.")
    msg = update.effective_message
    try:
        if media_kind == "photo":
            f, mime = await msg.photo[-1].get_file(), "image/jpeg"
        elif media_kind == "document":
            f, mime = await msg.document.get_file(), msg.document.mime_type or "application/pdf"
        else:
            f, mime = await msg.voice.get_file(), msg.voice.mime_type or "audio/ogg"
        data = bytes(await f.download_as_bytearray())
        part = types.Part.from_bytes(data=data, mime_type=mime)
        res = await asyncio.to_thread(client.models.generate_content, model=GEMINI_MODEL,
            contents=[part, prompt or "Bu içeriği kullanıcının dilinde dikkatlice analiz et."],
            config=types.GenerateContentConfig(system_instruction=SYSTEM_INSTRUCTION, temperature=0.2))
        await msg.reply_text((res.text or "مەزمۇننى چۈشىنىش مۇمكىن بولمىدى.")[:4000])
    except Exception:
        log.exception("multimodal error")
        await msg.reply_text("بۇ ھۆججەتنى تەھلىل قىلىشتا خاتالىق كۆرۈلدى.")

def menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("گۇرۇپپىدا سۆھبەت", callback_data="ai_start"),
         InlineKeyboardButton("شەخسىي سۆھبەت", callback_data="ai_private")],
        [InlineKeyboardButton("سۆھبەتنى ئاخىرلاشتۇرۇش", callback_data="ai_stop")]
    ])

def joined_status(s):
    return s in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)

async def is_member(context, uid):
    refs = REQUIRED_CHANNELS + ([REQUIRED_GROUP] if REQUIRE_GROUP_MEMBERSHIP and REQUIRED_GROUP else [])
    for ref in refs:
        try:
            m = await context.bot.get_chat_member(ref, uid)
            if not joined_status(m.status): return False
        except Exception: return False
    return True

async def start_cmd(update, context):
    if not update.message: return
    if not await is_member(context, update.effective_user.id):
        return await update.message.reply_text("بوتنى ئىشلىتىش ئۈچۈن ئالدى بىلەن بەلگىلەنگەن بارلىق قاناللارغا ئەزا بولۇڭ.")
    if update.effective_chat.type == ChatType.PRIVATE:
        active_ai_sessions.add((update.effective_chat.id, update.effective_user.id))
    await update.message.reply_text("ئەسسالامۇ ئەلەيكۇم! مەن مويسىپىت بۆرە. قانداق ياردەم قىلاي؟", reply_markup=menu())

async def buttons(update, context):
    q = update.callback_query
    await q.answer()
    key = (q.message.chat.id, q.from_user.id)
    if q.data in ("ai_start", "ai_private"):
        active_ai_sessions.add(key)
        await q.message.reply_text("سۆھبەت باشلاندى. سوئالىڭىزنى يېزىڭ.", reply_markup=menu())
    elif q.data == "ai_stop":
        active_ai_sessions.discard(key)
        chat_history.pop(key, None)
        with db() as c: c.execute("DELETE FROM history WHERE chat_id=? AND user_id=?", key)
        await q.message.reply_text("سۆھبەت ئاخىرلاشتى.")

# Broadcast
async def broadcast_cmd(update, context):
    msg = update.effective_message
    if not is_admin_user(update.effective_user.id): return await msg.reply_text("بۇ بۇيرۇق پەقەت بوت ئىگىسىگە خاس.")
    if update.effective_chat.type != ChatType.PRIVATE: return await msg.reply_text("بۇ بۇيرۇقنى بوت بىلەن شەخسىي پاراڭدا ئىشلىتىڭ.")
    if not msg.reply_to_message:
        return await msg.reply_text("ئالدى بىلەن ئۇچۇرنى ئەۋەتىڭ؛ ئاندىن ئۇنىڭغا Reply قىلىپ /broadcast يېزىڭ.")
    with db() as c: count = c.execute("SELECT COUNT(*) FROM groups").fetchone()[0]
    context.user_data["pending_broadcast"] = (msg.reply_to_message.chat_id, msg.reply_to_message.message_id)
    await msg.reply_text(f"📢 يوللاش تەييار!\nنىشان گۇرۇپپا سانى: {count}\n/broadcast_confirm — جەزملەشتۈرۈش\n/broadcast_cancel — بىكار قىلىش")

async def broadcast_cancel(update, context):
    if is_admin_user(update.effective_user.id) and update.effective_chat.type == ChatType.PRIVATE:
        context.user_data.pop("pending_broadcast", None)
        await update.effective_message.reply_text("يوللاش بىكار قىلىندى.")

async def broadcast_confirm(update, context):
    if not is_admin_user(update.effective_user.id) or update.effective_chat.type != ChatType.PRIVATE: return
    pending = context.user_data.pop("pending_broadcast", None)
    if not pending: return await update.effective_message.reply_text("ئالدى بىلەن /broadcast ئىشلىتىپ ئۇچۇر تاللاڭ.")
    source_chat, source_message = pending
    with db() as c: ids = [r[0] for r in c.execute("SELECT chat_id FROM groups").fetchall()]
    ok = failed = 0
    await update.effective_message.reply_text(f"📤 يوللاش باشلاندى. نىشان: {len(ids)} گۇرۇپپا.")
    for cid in ids:
        try:
            await context.bot.copy_message(chat_id=cid, from_chat_id=source_chat, message_id=source_message); ok += 1
        except RetryAfter as e:
            await asyncio.sleep(float(e.retry_after) + 1)
            try: await context.bot.copy_message(chat_id=cid, from_chat_id=source_chat, message_id=source_message); ok += 1
            except TelegramError: failed += 1
        except TelegramError as e:
            failed += 1; log.warning("Broadcast failed %s: %s", cid, e)
        await asyncio.sleep(0.08)
    await update.effective_message.reply_text(f"✅ تاماملاندى\nمۇۋەپپەقىيەتلىك: {ok}\nمەغلۇپ: {failed}\nجەمئىي: {len(ids)}")

async def track_bot_group(update, context):
    m = update.my_chat_member
    if not m or m.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP): return
    if m.new_chat_member.status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR):
        remember_group(m.chat)
    elif m.new_chat_member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        with db() as c: c.execute("DELETE FROM groups WHERE chat_id=?", (m.chat.id,))

# Quiz and points
QUIZ_BANK = [
 ("ئۇيغۇر يېزىقىدا قايسى يېزىق ئوڭدىن سولغا يېزىلىدۇ؟",["ئەرەب يېزىقى","لاتىن يېزىقى","كىرىل يېزىقى","ھەممىسى"],0,"ئۇيغۇر ئەرەب يېزىقى ئوڭدىن سولغا يېزىلىدۇ."),
 ("يەر شارىنىڭ تەبىئىي ھەمراھى قايسى؟",["مارس","ئاي","قۇياش","ۋېنېرا"],1,"ئاي يەر شارىنىڭ تەبىئىي ھەمراھى."),
 ("سۇنىڭ خىمىيەلىك فورمۇلاسى قايسى؟",["CO2","O2","H2O","NaCl"],2,"سۇنىڭ فورمۇلاسى H₂O."),
 ("تۈركىيەنىڭ پايتەختى قايسى شەھەر؟",["ئىستانبۇل","ئەنقەرە","ئىزمىر","بۇرسا"],1,"تۈركىيەنىڭ پايتەختى ئەنقەرە."),
 ("قۇياش سىستېمىسىدىكى ئەڭ چوڭ سەيياره قايسى؟",["يۇپىتېر","يەر","مارس","ساتۇرن"],0,"يۇپىتېر ئەڭ چوڭ سەيياره."),
 ("ئادەم بەدىنىدىكى قاننى پومپىلايدىغان ئەزا قايسى؟",["ئۆپكە","جىگەر","يۈرەك","بۆرەك"],2,"يۈرەك قاننى پومپىلايدۇ."),
 ("بىر يىلدا ئادەتتە قانچە كۈن بار؟",["360","365","366","364"],1,"ئادەتتىكى يىل 365 كۈن."),
 ("نۇرنىڭ بوشلۇقتىكى تېزلىكى تەخمىنەن قانچە؟",["300 مىڭ km/s","30 km/s","3 مىڭ km/s","150 km/s"],0,"نۇرنىڭ تېزلىكى سېكۇنتىغا تەخمىنەن 300 مىڭ كىلومېتىر.")
]

async def send_quiz(cid, context):
    with db() as c: row = c.execute("SELECT quiz_enabled FROM groups WHERE chat_id=?", (cid,)).fetchone()
    if row and row[0]:
        q, opts, correct, explain = random.choice(QUIZ_BANK)
        try:
            poll = await context.bot.send_poll(cid, q, opts, type="quiz", correct_option_id=correct, is_anonymous=False, explanation=explain)
            context.bot_data.setdefault("quiz_map", {})[poll.poll.id] = (cid, correct)
        except Exception: log.exception("quiz send failed")

async def daily_quiz(context):
    with db() as c: ids = [r[0] for r in c.execute("SELECT chat_id FROM groups WHERE quiz_enabled=1")]
    for cid in ids:
        await send_quiz(cid, context); await asyncio.sleep(0.15)

async def poll_answer(update, context):
    a = update.poll_answer
    meta = context.bot_data.setdefault("quiz_map", {}).get(a.poll_id)
    if not meta or not a.option_ids: return
    cid, correct = meta
    if a.option_ids[0] != correct: return
    uid, name = a.user.id, a.user.full_name
    with db() as c:
        cur = c.execute("INSERT OR IGNORE INTO poll_scores(poll_id,user_id) VALUES(?,?)", (a.poll_id, uid))
        if cur.rowcount:
            c.execute("""INSERT INTO scores(chat_id,user_id,name,points,correct) VALUES(?,?,?,1,1)
                ON CONFLICT(chat_id,user_id) DO UPDATE SET name=excluded.name,points=points+1,correct=correct+1""", (cid,uid,name))
            awarded = True
        else: awarded = False
    if awarded:
        try: await context.bot.send_message(cid, f"👏 {name} توغرا جاۋاب بەردى! +1 نومۇر.")
        except Exception: pass

# Group moderation and statistics
async def welcome(update, context):
    if not update.message: return
    remember_group(update.effective_chat)
    for u in update.message.new_chat_members or []:
        if not u.is_bot:
            await update.message.reply_text(f"ئەسسالامۇ ئەلەيكۇم، {u.full_name}! گۇرۇپپىمىزغا خۇش كەپسىز! 🐺\nقائىدىلەر: /rules")

async def group_guard(update, context):
    msg, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not msg or not user or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP) or user.is_bot: return
    remember_group(chat)
    if await is_group_admin(update, context): return
    body = msg.text or msg.caption or ""
    with db() as c:
        c.execute("""INSERT INTO activity(chat_id,user_id,name,messages) VALUES(?,?,?,1)
        ON CONFLICT(chat_id,user_id) DO UPDATE SET name=excluded.name,messages=messages+1""", (chat.id,user.id,user.full_name))
        row = c.execute("SELECT anti_spam,block_links FROM groups WHERE chat_id=?", (chat.id,)).fetchone()
    q = recent_messages[(chat.id,user.id)]
    if body and body in [x[0] for x in q]:
        try: await msg.delete(); await msg.reply_text("تەكرار ئۇچۇر يوللاشتىن ساقلىنىڭ.")
        except Exception: pass
        return
    if body: q.append((body,time.time()))
    anti, links = row if row else (1,0)
    if links and re.search(r"https?://|t\.me/|www\.", body, re.I):
        try: await msg.delete()
        except Exception: pass
    elif anti and len(body) > 3500:
        try: await msg.delete()
        except Exception: pass

async def warn_cmd(update, context):
    if not await require_admin(update,context): return
    target = update.effective_message.reply_to_message
    if not target: return await update.message.reply_text("ئەزانىڭ ئۇچۇرىغا Reply قىلىپ /warn يېزىڭ.")
    uid,cid = target.from_user.id,update.effective_chat.id
    with db() as c:
        c.execute("INSERT INTO warnings VALUES(?,?,1) ON CONFLICT(chat_id,user_id) DO UPDATE SET count=count+1",(cid,uid))
        n = c.execute("SELECT count FROM warnings WHERE chat_id=? AND user_id=?",(cid,uid)).fetchone()[0]
    await update.message.reply_text(f"⚠️ {target.from_user.full_name} ئاگاھلاندۇرۇلدى. جەمئىي: {n}")
    if n >= 3:
        try: await context.bot.ban_chat_member(cid,uid); await update.message.reply_text("3 ئاگاھلاندۇرۇشقا يەتكەنلىكتىن ئەزا چەكلەندى.")
        except Exception: await update.message.reply_text("بوتقا چەكلەش ھوقۇقى بېرىلمىگەن بولۇشى مۇمكىن.")

async def ban_cmd(update,context):
    if not await require_admin(update,context): return
    target=update.effective_message.reply_to_message
    if not target: return await update.message.reply_text("ئەزانىڭ ئۇچۇرىغا Reply قىلىپ /ban يېزىڭ.")
    try: await context.bot.ban_chat_member(update.effective_chat.id,target.from_user.id); await update.message.reply_text("ئەزا چەكلەندى.")
    except Exception: await update.message.reply_text("چەكلەش مەغلۇپ بولدى؛ بوت ھوقۇقىنى تەكشۈرۈڭ.")

async def unban_cmd(update,context):
    if not await require_admin(update,context): return
    if not context.args: return await update.message.reply_text("ئىشلىتىش: /unban USER_ID")
    try: await context.bot.unban_chat_member(update.effective_chat.id,int(context.args[0])); await update.message.reply_text("چەكلەش بىكار قىلىندى.")
    except Exception: await update.message.reply_text("USER_ID ياكى ھوقۇقنى تەكشۈرۈڭ.")

async def rules_cmd(update,context):
    cid=update.effective_chat.id
    if context.args:
        if not await require_admin(update,context): return
        remember_group(update.effective_chat)
        with db() as c: c.execute("UPDATE groups SET rules=? WHERE chat_id=?",(" ".join(context.args),cid))
        return await update.message.reply_text("گۇرۇپپا قائىدىسى ساقланды.")
    with db() as c: r=c.execute("SELECT rules FROM groups WHERE chat_id=?",(cid,)).fetchone()
    await update.message.reply_text("📜 گۇرۇپپا قائىدىسى:\n"+(r[0] if r and r[0] else "ھازىرچە قائىدە بېكىتىلمىگەن."))

async def mod_setting(update,context,key,value):
    if not await require_admin(update,context): return
    remember_group(update.effective_chat)
    with db() as c: c.execute(f"UPDATE groups SET {key}=? WHERE chat_id=?",(value,update.effective_chat.id))
    await update.message.reply_text("تەڭشەك ساقланды.")

async def antispam_on(u,c): await mod_setting(u,c,"anti_spam",1)
async def antispam_off(u,c): await mod_setting(u,c,"anti_spam",0)
async def links_on(u,c): await mod_setting(u,c,"block_links",1)
async def links_off(u,c): await mod_setting(u,c,"block_links",0)
async def quiz_on(u,c): await mod_setting(u,c,"quiz_enabled",1)
async def quiz_off(u,c): await mod_setting(u,c,"quiz_enabled",0)

async def top_cmd(update,context):
    with db() as c: rows=c.execute("SELECT name,points,correct FROM scores WHERE chat_id=? ORDER BY points DESC,correct DESC LIMIT 10",(update.effective_chat.id,)).fetchall()
    if not rows: return await update.message.reply_text("ھازىرچە نومۇر يوق. مۇسابىقىگە قاتنىشىڭ!")
    await update.message.reply_text("🏆 مويسىپىت بۆرە بىلىم رەت تەرتىپى\n"+"\n".join(f"{i+1}. {n} — {p} نومۇر" for i,(n,p,_) in enumerate(rows)))

async def activity_cmd(update,context):
    with db() as c: rows=c.execute("SELECT name,messages FROM activity WHERE chat_id=? ORDER BY messages DESC LIMIT 10",(update.effective_chat.id,)).fetchall()
    if not rows: return await update.message.reply_text("ھازىرچە سانلىق مەلۇمات يوق.")
    await update.message.reply_text("📊 ئەڭ ئاكتىپ ئەزالار\n"+"\n".join(f"{i+1}. {n} — {v} ئۇچۇر" for i,(n,v) in enumerate(rows)))

async def suggest_cmd(update,context):
    body=" ".join(context.args).strip()
    if not body: return await update.message.reply_text("ئىشلىتىش: /taklif تەكلىپ مەزمۇنى")
    with db() as c: c.execute("INSERT INTO suggestions(chat_id,user_id,name,body,created) VALUES(?,?,?,?,?)",(update.effective_chat.id,update.effective_user.id,update.effective_user.full_name,body,time.time()))
    await update.message.reply_text("تەكلىپىڭىز قوبۇل قىلىندى. رەھمەت!")
    if ADMIN_ID:
        try: await context.bot.send_message(ADMIN_ID,f"💡 يېڭى تەكلىپ\n{update.effective_user.full_name}: {body}")
        except Exception: pass

async def poll_cmd(update,context):
    if not await require_admin(update,context): return
    raw=" ".join(context.args).split("|")
    if len(raw)<3: return await update.message.reply_text("ئىشلىتىش: /poll سوئال | تاللاش 1 | تاللاش 2")
    await context.bot.send_poll(update.effective_chat.id,raw[0],raw[1:],is_anonymous=False)

async def admin_cmd(update,context):
    if not await require_admin(update,context): return
    await update.message.reply_text(
      "🐺 مويسىپىت بۆرە باشقۇرۇش\n/rules قائىدە\n/warn (reply)\n/ban (reply)\n/unban ID\n"
      "/antispam_on ياكى /antispam_off\n/links_on ياكى /links_off\n/quiz_on ياكى /quiz_off\n"
      "/quiz_now\n/poll سوئال | تاللاش1 | تاللاش2\n/top\n/activity\n/taklif تېكىست\n/health\n"
      "/broadcast — ئومۇمىي ئۇچۇر\n/broadcast_confirm — جەزملەشتۈرۈش\n/broadcast_cancel — بىكار قىلىش")

async def quiz_now(update,context):
    if await require_admin(update,context): await send_quiz(update.effective_chat.id,context)

async def notify_admin_private_qa(context,user,question,answer):
    if not ADMIN_ID: return
    username=f"@{user.username}" if user.username else "(username يوق)"
    data=f"📩 يېڭى شەخسىي سوئال\n👤 {user.full_name}\n🔗 {username}\n🆔 {user.id}\n\n❓ {question}\n\n🤖 {answer}"
    for i in range(0,len(data),4000): await context.bot.send_message(ADMIN_ID,data[i:i+4000])

async def ai_message(update,context):
    msg,chat,user=update.effective_message,update.effective_chat,update.effective_user
    if not msg or not user: return
    if chat.type in (ChatType.GROUP,ChatType.SUPERGROUP):
        botname=context.bot.username or ""
        mentioned=bool(botname and msg.text and ("@"+botname.lower()) in msg.text.lower())
        replied=bool(msg.reply_to_message and msg.reply_to_message.from_user and msg.reply_to_message.from_user.id==context.bot.id)
        key=(chat.id,user.id)
        if key not in active_ai_sessions and not mentioned and not replied: return
    else: key=(chat.id,user.id)
    if not await is_member(context,user.id):
        return await msg.reply_text("بوتنى ئىشلىتىش ئۈچۈن ئالدى بىلەن بەلگىلەنگەن قاناللارغا ئەزا بولۇڭ.")
    text=(msg.text or "").strip()
    if not text: return
    try:
        answer=await generate_reply(key,text)
        add_history(key,"user",text); add_history(key,"assistant",answer)
        await msg.reply_text(answer[:4000],reply_markup=menu(),disable_web_page_preview=True)
        if chat.type==ChatType.PRIVATE:
            try: await notify_admin_private_qa(context,user,text,answer)
            except Exception: log.exception("Admin notification failed")
    except Exception:
        log.exception("AI text error")
        await msg.reply_text("ھازىر جاۋاب ھاسىل قىلىشتا خاتالىق كۆرۈلدى. سەل تۇرۇپ قايتا سىناڭ.")

async def media_handler(update,context):
    msg=update.effective_message
    if msg.photo: await multimodal_reply(update,context,msg.caption or "رەسىمنى تەھلىل قىل.","photo")
    elif msg.document and (msg.document.mime_type=="application/pdf" or (msg.document.file_name or "").lower().endswith(".pdf")):
        await multimodal_reply(update,context,msg.caption or "PDF ھۆججىتىنى قىسقىچە چۈشەندۈر.","document")
    elif msg.voice: await multimodal_reply(update,context,msg.caption or "ئاۋازنى تېكىستكە ئايلاندۇرۇپ چۈشەندۈر.","voice")

async def summarize_cmd(update,context):
    msg=update.effective_message; target=msg.reply_to_message
    if not target or not target.text: return await msg.reply_text("قىسقارتىش ئۈچۈن ئۇچۇرغا Reply قىلىپ /qisqart يېزىڭ.")
    try:
        ans=await generate_reply((update.effective_chat.id,update.effective_user.id),"تۆۋەندىكى تېكىستنى مۇھىم نۇقتىلىرىنى ساقلاپ قىسقارتىپ بەر:\n"+target.text)
        await msg.reply_text(ans[:4000])
    except Exception: await msg.reply_text("قىسقارتىش مەغلۇپ بولدى.")

async def backup_job(context):
    if not ADMIN_ID: return
    try:
        with open(DB_PATH,"rb") as f:
            await context.bot.send_document(ADMIN_ID,document=f,filename="moysipit_backup.sqlite3",caption="مويسىپىت بۆرە ساندان زاپاس نۇسخىسى")
    except Exception: log.exception("backup failed")

async def health_cmd(update,context):
    if not await require_admin(update,context): return
    with db() as c:
        groups=c.execute("SELECT COUNT(*) FROM groups").fetchone()[0]
        members=c.execute("SELECT COUNT(*) FROM scores").fetchone()[0]
    await update.message.reply_text(f"✅ بوت ئىشلەۋاتىدۇ\nگۇرۇپپىلار: {groups}\nنومۇر توپلىغان ئەزالار: {members}\nSQLite: OK\nGemini: {'تەڭشەلگەن' if client else 'تەڭشەلمىگەن'}\nGoogle Search: Gemini تەمىنلىسە ئىشلىتىلىدۇ")

async def error_handler(update,context):
    e=context.error
    if isinstance(e,RetryAfter): await asyncio.sleep(float(e.retry_after)+0.5)
    else: log.exception("telegram error",exc_info=e)

def main():
    if not BOT_TOKEN: raise RuntimeError("TELEGRAM_BOT_TOKEN تەڭشەلمىگەن")
    init_db()
    app=ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(ChatMemberHandler(track_bot_group,ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CommandHandler("start",start_cmd))
    app.add_handler(CommandHandler("broadcast",broadcast_cmd))
    app.add_handler(CommandHandler("broadcast_confirm",broadcast_confirm))
    app.add_handler(CommandHandler("broadcast_cancel",broadcast_cancel))
    app.add_handler(CallbackQueryHandler(buttons))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS,welcome))
    for name,fn in [
        ("warn",warn_cmd),("ban",ban_cmd),("unban",unban_cmd),("rules",rules_cmd),
        ("antispam_on",antispam_on),("antispam_off",antispam_off),("links_on",links_on),
        ("links_off",links_off),("quiz_on",quiz_on),("quiz_off",quiz_off),("quiz_now",quiz_now),
        ("top",top_cmd),("activity",activity_cmd),("taklif",suggest_cmd),("poll",poll_cmd),
        ("admin",admin_cmd),("health",health_cmd),("qisqart",summarize_cmd)]:
        app.add_handler(CommandHandler(name,fn))
    app.add_handler(PollAnswerHandler(poll_answer))
    app.add_handler(MessageHandler(filters.PHOTO|filters.VOICE|filters.Document.PDF,media_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,ai_message))
    app.add_handler(MessageHandler((filters.TEXT|filters.CAPTION) & ~filters.COMMAND,group_guard),group=1)
    app.add_error_handler(error_handler)
    if app.job_queue:
        from datetime import time as dt_time
        app.job_queue.run_daily(daily_quiz,time=dt_time(QUIZ_HOUR,QUIZ_MINUTE))
        app.job_queue.run_repeating(backup_job,interval=86400,first=86400)
    else: log.warning("JobQueue يوق؛ python-telegram-bot[job-queue] قاچىلاڭ")
    if RENDER_URL:
        url=f"{RENDER_URL}/{WEBHOOK_PATH}"
        app.run_webhook(listen="0.0.0.0",port=PORT,url_path=WEBHOOK_PATH,webhook_url=url,drop_pending_updates=True)
    else: app.run_polling(drop_pending_updates=True)

if __name__=="__main__":
    main()
