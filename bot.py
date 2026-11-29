from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup
)

from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

TOKEN = "9029145857:AAFUDQDWcbYQij7Ep-qVK5TyBHJIZxls4Ys"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    await update.message.reply_text(
        "🐺 مەن مويسىپىت بۆرە.\n\nسىزگە قانداق ياردىمىم لازىم؟"
    )


async def button(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query

    await query.answer()

    if query.data == "group_chat":

        await query.message.reply_text(
            f"""
{query.from_user.first_name}

 🐺 مەن مويسىپىت بۆرە.
سوئالىڭىزنى يېزىڭ.
"""
        )


async def cevap(update: Update, context: ContextTypes.DEFAULT_TYPE):

    text = update.message.text.lower()

    if "salam" in text or " ئەسسالامۇ ئەلەيكۇم" in text:
        await update.message.reply_text(
            "🐺 ۋەئەلەيكۇم ئەسسالام دوستۇم 🌹"
        )

    else:
        await update.message.reply_text(
            "🐺 مەن مويسىپىت بۆرە.\nسوئالىڭىزنى تېخىمۇ چۈشەندۈرۈپ يېزىڭ."
        )


async def hosgeldin(update: Update, context: ContextTypes.DEFAULT_TYPE):

    for uye in update.message.new_chat_members:

        keyboard = [
            [
                InlineKeyboardButton(
                    "🐺 گۇرۇپتا سۆھبەت  ",
                    callback_data="group_chat"
                )
            ],
            [
                InlineKeyboardButton(
                    "🤖  خۇسۇسىي سۆھبەت",
                    url="https://t.me/Sirdax_bot"
                )
            ]
        ]

        reply_markup = InlineKeyboardMarkup(keyboard)

        await update.message.reply_text(
            f"""
 {uye.first_name}
🌹 ئەسسالامۇ ئەلەيكۇم

قەلب خىتابى سىرداشلار توپىغا كىرگەنلىكىڭىزنى قىزغىن قارشى ئالىمىز.

🐺 مەن بۇ توپنىڭ سۈنئىي ئەقىل ياردەمچىسى مويسىپىت بۆرە.

مەن سىزگە:

✅ سۆھبەتلىشىش
✅ سوئاللارغا جاۋاب بېرىش
✅ تەرجىمە قىلىش
✅ تېكىست تەھرىرلەش
✅ پىلان تۈزۈش
✅ كۈندىلىك تۇرمۇش مەسلىھەتلىرى

قاتارلىق ئىشلاردا ياردەم قىلالايمەن.

ئەگەر مەن بىلەن گۇرۇپتا سۆھبەتلەشمەكچى بولسىڭىز:

🐺 گۇرۇپتا سۆھبەت

نى بېسىڭ.

ئەگەر مەن بىلەن ئايرىم سۆزلەشمەكچى بولسىڭىز:

🤖 خۇسۇسىي سۆھبەت

نى بېسىڭ.

قەلب خىتابى ئائىلىسىگە يەنە بىر قېتىم خۇش كەلدىڭىز. 





""",
            reply_markup=reply_markup
        )


app = Application.builder().token(TOKEN).build()

app.add_handler(CommandHandler("start", start))
app.add_handler(CommandHandler("start", start))

app.add_handler(CallbackQueryHandler(button))

app.add_handler(
    MessageHandler(
        filters.StatusUpdate.NEW_CHAT_MEMBERS,
        hosgeldin
    )
)

app.add_handler(
    MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        cevap
    )
)

print("🐺")

app.run_polling()