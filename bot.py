"""
Telegram-бот ГЕМИНАТОР — OpenRouter с ротацией моделей
"""

import logging
import json
import base64
import httpx
import tempfile
import os
import asyncio
from datetime import datetime
from pathlib import Path

from telegram import (
    Update, BotCommand, InlineKeyboardButton, InlineKeyboardMarkup
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, filters, ContextTypes,
)

from config import (
    TELEGRAM_TOKEN, GEMINI_API_KEY,
    MAX_HISTORY, ALLOWED_USERS, DATA_DIR,
    DEFAULT_MODEL, ADMIN_ID,
)

Path(DATA_DIR).mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(Path(DATA_DIR) / "bot.log", encoding="utf-8"),
    ]
)
logger = logging.getLogger(__name__)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Список моделей для ротации — если первая не работает, пробуем следующую
# ==================== СПИСОК МОДЕЛЕЙ ====================

FREE_MODELS = [  # Для обычных текстовых запросов
    "openrouter/free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nvidia/nemotron-3-super-120b-a12b:free",
    "nex-agi/nex-n2-pro:free",
    "google/gemma-4-31b-it:free",
]

VISION_MODELS = [  # Специально для запросов с картинками
    "openrouter/free",                                           # ← Сам выбирает vision-модель
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",       # Лучшая бесплатная мультимодальная
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-nano-12b-v2-vl:free",
    "google/gemma-4-26b-a4b-it:free",
]
async def ask_ai(prompt, image_base64=None):
    messages = []
    
    # Системный промпт
    messages.append({
        "role": "system",
        "content": "Ты полезный ассистент. Отвечай на русском языке. Будь максимально точным и подробным."
    })
    
    user_content = []
    
    if image_base64:
        user_content.append({"type": "text", "text": prompt})
        user_content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}
        })
    else:
        user_content = prompt
    
    messages.append({"role": "user", "content": user_content})
    
    # Используем модель
    model = get_model(is_vision=bool(image_base64))
    
    # ... дальше твой запрос к OpenRouter

# ==================== ВЫБОР МОДЕЛИ ====================

def get_model(is_vision=False):
    """Выбирает модель в зависимости от того, есть ли картинка"""
    models = VISION_MODELS if is_vision else FREE_MODELS
    # Простая ротация
    if not hasattr(get_model, "index"):
        get_model.index = 0
    model = models[get_model.index % len(models)]
    get_model.index = (get_model.index + 1) % len(models)
    return model
MODELS = {
    "flash": FREE_MODELS[0],   # openrouter/free
    "pro": FREE_MODELS[0],     # тоже openrouter/free
}

ROLES = {
    "default":    ("🤖 Ассистент",    "Ты полезный AI-ассистент. Отвечай кратко и по делу. Никогда не повторяй вопрос пользователя."),
    "teacher":    ("👨‍🏫 Учитель",      "Ты терпеливый учитель. Объясняй просто, с примерами, как для школьника."),
    "coder":      ("💻 Программист",  "Ты опытный программист. Давай чистый код с комментариями."),
    "translator": ("🌐 Переводчик",   "Ты профессиональный переводчик. Определи язык и переводи на русский (или английский если текст на русском)."),
    "summarizer": ("📝 Суммаризатор", "Ты эксперт по суммаризации. Выделяй ключевые мысли, структурируй по пунктам."),
    "psycho":     ("🧠 Психолог",     "Ты эмпатичный психолог. Слушай внимательно, задавай вопросы, поддерживай."),
    "sarcastic":  ("😈 Саркастик",    "Ты саркастичный AI с чёрным юмором. Отвечай с иронией, но по делу."),
}

user_states: dict[int, dict] = {}


def state_file(user_id: int) -> Path:
    return Path(DATA_DIR) / f"user_{user_id}.json"


def load_state(user_id: int) -> dict:
    path = state_file(user_id)
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "history": [],
        "role": "default",
        "model": DEFAULT_MODEL,
        "stats": {"messages": 0, "images": 0, "voice": 0, "docs": 0},
        "created": datetime.now().isoformat(),
    }


def save_state(user_id: int):
    try:
        with open(state_file(user_id), "w", encoding="utf-8") as f:
            json.dump(user_states[user_id], f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Ошибка сохранения {user_id}: {e}")


def get_state(user_id: int) -> dict:
    if user_id not in user_states:
        user_states[user_id] = load_state(user_id)
    return user_states[user_id]


def trim_history(history: list) -> list:
    max_msgs = MAX_HISTORY * 2
    return history[-max_msgs:] if len(history) > max_msgs else history


def is_allowed(user_id: int) -> bool:
    if not ALLOWED_USERS:
        return True
    return user_id in ALLOWED_USERS


async def send_long(update: Update, text: str):
    if not text or not text.strip():
        text = "⚠️ Получен пустой ответ."
    for i in range(0, len(text), 4096):
        await update.message.reply_text(text[i:i+4096])


async def _call_openrouter(messages: list, model: str) -> str:
    """Один запрос к OpenRouter. Возвращает текст или выбрасывает исключение."""
    async with httpx.AsyncClient(timeout=60) as http:
        resp = await http.post(
            OPENROUTER_URL,
            headers={
                "Authorization": f"Bearer {GEMINI_API_KEY}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://t.me/TheGeminatorBot",
                "X-Title": "Geminator Bot",
            },
            json={
                "model": model,
                "messages": messages,
                "temperature": 0.7,
                "max_tokens": 2048,
            }
        )
    logger.info(f"OpenRouter [{model}] -> HTTP {resp.status_code}")
    data = resp.json()
    if resp.status_code == 429:
        raise Exception("429")
    if resp.status_code != 200:
        err = data.get("error", {}).get("message", str(data))
        raise Exception(f"HTTP {resp.status_code}: {err}")
    content = data["choices"][0]["message"]["content"]
    if not content or not content.strip():
        raise Exception("Пустой ответ")
    return content


async def _ask_with_rotation(messages: list, model_list: list) -> str:
    """Пробует модели по очереди до первого успешного ответа."""
    last_error = None
    for model in model_list:
        try:
            reply = await _call_openrouter(messages, model)
            logger.info(f"Успешно использована модель: {model}")
            return reply
        except Exception as e:
            logger.warning(f"Модель {model} не сработала: {repr(e)}")
            last_error = e
            await asyncio.sleep(1)
    raise Exception(f"Все модели недоступны. Последняя ошибка: {last_error}")


async def _ask_openrouter(update: Update, uid: int, user_text: str, image_b64: str = None):
    await update.message.chat.send_action("typing")
    state = get_state(uid)
    history = state["history"]
    model_key = state.get("model", DEFAULT_MODEL)
    system_prompt = ROLES.get(state.get("role", "default"), ROLES["default"])[1]

    # Выбираем список моделей
    if image_b64:
        model_list = VISION_MODELS
    elif model_key == "pro":
        model_list = FREE_MODELS[1:] + [FREE_MODELS[0]]
    else:
        model_list = FREE_MODELS

    # Формируем сообщения
    messages = [{"role": "system", "content": system_prompt}]
    for msg in history:
        messages.append({
            "role": msg["role"].replace("model", "assistant"),
            "content": msg["parts"][0]["text"]
        })

    if image_b64:
        messages.append({
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                {"type": "text", "text": user_text}
            ]
        })
    else:
        messages.append({"role": "user", "content": user_text})

    try:
        reply = await _ask_with_rotation(messages, model_list)
        history.append({"role": "user",  "parts": [{"text": user_text}]})
        history.append({"role": "model", "parts": [{"text": reply}]})
        state["history"] = trim_history(history)
        save_state(uid)
        await send_long(update, reply)
    except Exception as e:
        logger.error(f"Ошибка: {e}")
        err = str(e).lower()
        if "429" in err or "rate" in err:
            msg = "⚠️ Все модели перегружены. Подожди минуту."
        elif "401" in err or "auth" in err or "invalid" in err:
            msg = "⚠️ Неверный API-ключ OpenRouter. Проверь GEMINI_API_KEY в .env"
        elif "402" in err or "credits" in err:
            msg = "⚠️ Недостаточно кредитов на OpenRouter."
        else:
            msg = f"⚠️ Ошибка: {str(e)[:200]}"
        await update.message.reply_text(msg)


# ══════════════════════════════════════════════
# КОМАНДЫ
# ══════════════════════════════════════════════

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_allowed(user.id):
        await update.message.reply_text("⛔ У вас нет доступа.")
        return
    get_state(user.id)
    await update.message.reply_text(
        f"👋 Привет, {user.first_name}!\n\n"
        "Я ГЕМИНАТОР — умный чат-бот.\n\n"
        "Умею:\n"
        "• 💬 Вести диалог с памятью контекста\n"
        "• 🖼 Анализировать изображения\n"
        "• 🎤 Расшифровывать голосовые\n"
        "• 📄 Читать документы\n"
        "• 🎭 Менять роли\n\n"
        "Напиши /help для всех команд."
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update.effective_user.id): return
    await update.message.reply_text(
        "📖 Команды\n\n"
        "/new — очистить историю\n"
        "/role — сменить роль бота\n"
        "/model — сменить модель\n"
        "/translate [текст] — перевести\n"
        "/summarize [текст] — пересказать\n"
        "/code — режим программиста\n"
        "/stats — статистика\n\n"
        "🖼 Фото — анализ изображения\n"
        "🎤 Голосовое — расшифровка\n"
        "📄 Файл — анализ документа"
    )


async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    state = get_state(uid)
    state["history"] = []
    save_state(uid)
    role_name = ROLES.get(state["role"], ROLES["default"])[0]
    await update.message.reply_text(f"🔄 История очищена!\nРоль: {role_name} | Модель: {state['model']}")


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    state = get_state(uid)
    s = state["stats"]
    role_name = ROLES.get(state["role"], ROLES["default"])[0]
    await update.message.reply_text(
        f"📊 Статистика\n\n"
        f"💬 Текстовых: {s['messages']}\n"
        f"🖼 Изображений: {s['images']}\n"
        f"🎤 Голосовых: {s.get('voice', 0)}\n"
        f"📄 Документов: {s['docs']}\n\n"
        f"🧠 В памяти: {len(state['history'])//2}/{MAX_HISTORY}\n"
        f"🎭 Роль: {role_name}\n"
        f"🤖 Модель: {state['model']}\n"
        f"📅 С: {state.get('created','—')[:10]}"
    )


async def cmd_role(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    current = get_state(uid).get("role", "default")
    buttons, row = [], []
    for key, (label, _) in ROLES.items():
        mark = " ✅" if key == current else ""
        row.append(InlineKeyboardButton(label + mark, callback_data=f"role:{key}"))
        if len(row) == 2:
            buttons.append(row); row = []
    if row:
        buttons.append(row)
    await update.message.reply_text(
        "🎭 Выбери роль:\n(история будет очищена)",
        reply_markup=InlineKeyboardMarkup(buttons)
    )


async def cb_role(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    uid = query.from_user.id
    key = query.data.split(":")[1]
    state = get_state(uid)
    state["role"] = key
    state["history"] = []
    save_state(uid)
    await query.edit_message_text(f"✅ Роль: {ROLES[key][0]}\nИстория очищена.")


async def cmd_model(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    current = get_state(uid).get("model", DEFAULT_MODEL)
    desc = {"flash": "⚡ Flash", "pro": "🧠 Pro"}
    buttons = [[
        InlineKeyboardButton(d + (" ✅" if k == current else ""), callback_data=f"model:{k}")
    ] for k, d in desc.items()]
    await update.message.reply_text("🤖 Выбери модель:", reply_markup=InlineKeyboardMarkup(buttons))


async def cb_model(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    uid = query.from_user.id
    key = query.data.split(":")[1]
    get_state(uid)["model"] = key
    save_state(uid)
    await query.edit_message_text(f"✅ Модель: {key}")


async def cmd_translate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    args = " ".join(context.args) if context.args else ""
    if args:
        get_state(uid)["stats"]["messages"] += 1
        await _ask_openrouter(update, uid, f"Переведи текст:\n{args}")
    else:
        await update.message.reply_text("Напиши: /translate Hello world")


async def cmd_summarize(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    args = " ".join(context.args) if context.args else ""
    if args:
        get_state(uid)["stats"]["messages"] += 1
        await _ask_openrouter(update, uid, f"Кратко суммаризируй:\n{args}")
    else:
        await update.message.reply_text("Напиши: /summarize [текст]")


async def cmd_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    state = get_state(uid)
    state["role"] = "coder"
    state["history"] = []
    save_state(uid)
    await update.message.reply_text("💻 Режим программиста активирован!")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid):
        await update.message.reply_text("⛔ Нет доступа.")
        return

    TRIGGERS = ["бот", "bot", "геминатор", "geminator"]
    if update.message.chat.type != "private":
        text_lower = update.message.text.lower()
        bot_username = f"@{context.bot.username.lower()}"
        is_reply_to_bot = (
            update.message.reply_to_message and
            update.message.reply_to_message.from_user.id == context.bot.id
        )
        has_trigger = any(t in text_lower for t in TRIGGERS)
        has_mention = bot_username in text_lower
        if not (is_reply_to_bot or has_trigger or has_mention):
            return

    state = get_state(uid)
    state["stats"]["messages"] += 1
    save_state(uid)
    await _ask_openrouter(update, uid, update.message.text)


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    await update.message.chat.send_action("typing")
    state = get_state(uid)
    state["stats"]["images"] += 1
    save_state(uid)
    caption = update.message.caption or "Опиши это изображение подробно."
    try:
        photo = update.message.photo[-1]
        file = await context.bot.get_file(photo.file_id)
        file_bytes = bytes(await file.download_as_bytearray())
        image_b64 = base64.b64encode(file_bytes).decode()
        await _ask_openrouter(update, uid, caption, image_b64=image_b64)
    except Exception as e:
        logger.error(f"Ошибка фото: {e}")
        await update.message.reply_text("⚠️ Не удалось обработать изображение.")


_whisper_model = None


def _get_whisper_model():
    global _whisper_model
    if _whisper_model is None:
        import whisper
        logger.info("Загрузка Whisper...")
        _whisper_model = whisper.load_model("base")
        logger.info("Whisper загружен.")
    return _whisper_model


async def transcribe_voice(file_bytes: bytes) -> str:
    loop = asyncio.get_event_loop()
    def _transcribe():
        with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name
        try:
            model = _get_whisper_model()
            result = model.transcribe(tmp_path, language="ru")
            return result["text"].strip()
        finally:
            os.unlink(tmp_path)
    return await loop.run_in_executor(None, _transcribe)


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    await update.message.chat.send_action("typing")
    state = get_state(uid)
    state["stats"]["voice"] = state["stats"].get("voice", 0) + 1
    save_state(uid)
    try:
        file = await context.bot.get_file(update.message.voice.file_id)
        file_bytes = bytes(await file.download_as_bytearray())
        await update.message.reply_text("🎤 Расшифровываю...")
        text = await transcribe_voice(file_bytes)
        if not text:
            await update.message.reply_text("⚠️ Не удалось распознать речь.")
            return
        await update.message.reply_text(f"📝 Распознано:\n{text}")
        state["stats"]["messages"] += 1
        save_state(uid)
        await _ask_openrouter(update, uid, text)
    except Exception as e:
        logger.error(f"Ошибка голосового: {e}")
        await update.message.reply_text(f"⚠️ Ошибка: {str(e)[:200]}")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_allowed(uid): return
    await update.message.chat.send_action("typing")
    state = get_state(uid)
    doc = update.message.document
    caption = update.message.caption or "Проанализируй содержимое."
    if doc.file_size and doc.file_size > 10 * 1024 * 1024:
        await update.message.reply_text("⚠️ Файл слишком большой (макс 10 МБ).")
        return
    state["stats"]["docs"] += 1
    save_state(uid)
    try:
        file = await context.bot.get_file(doc.file_id)
        file_bytes = bytes(await file.download_as_bytearray())
        text_content = file_bytes.decode("utf-8", errors="replace")
        prompt = f"Файл «{doc.file_name}»:\n\n{text_content[:15000]}\n\n{caption}"
        await _ask_openrouter(update, uid, prompt)
    except Exception as e:
        logger.error(f"Ошибка документа: {e}")
        await update.message.reply_text("⚠️ Не удалось обработать документ.")


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid != ADMIN_ID:
        await update.message.reply_text("⛔ Только для администратора.")
        return
    files = list(Path(DATA_DIR).glob("user_*.json"))
    total_msg = sum(user_states[u]["stats"]["messages"] for u in user_states if "stats" in user_states[u])
    await update.message.reply_text(
        f"🛠 Статистика\n\n"
        f"👥 Пользователей: {len(user_states)}\n"
        f"💾 Файлов: {len(files)}\n"
        f"💬 Сообщений: {total_msg}"
    )


async def post_init(application: Application):
    await application.bot.set_my_commands([
        BotCommand("start",     "▶️ Запустить бота"),
        BotCommand("help",      "📖 Все команды"),
        BotCommand("new",       "🔄 Новый диалог"),
        BotCommand("role",      "🎭 Сменить роль"),
        BotCommand("model",     "🤖 Сменить модель"),
        BotCommand("translate", "🌐 Перевести текст"),
        BotCommand("summarize", "📝 Суммаризировать"),
        BotCommand("code",      "💻 Режим кода"),
        BotCommand("stats",     "📊 Статистика"),
    ])
    logger.info("Команды зарегистрированы.")


def main():
    Path(DATA_DIR).mkdir(parents=True, exist_ok=True)
    logger.info(f"Данные: {DATA_DIR}")
    app = (
        Application.builder()
        .token(TELEGRAM_TOKEN)
        .post_init(post_init)
        .build()
    )
    app.add_handler(CommandHandler("start",     cmd_start))
    app.add_handler(CommandHandler("help",      cmd_help))
    app.add_handler(CommandHandler("new",       cmd_new))
    app.add_handler(CommandHandler("role",      cmd_role))
    app.add_handler(CommandHandler("model",     cmd_model))
    app.add_handler(CommandHandler("translate", cmd_translate))
    app.add_handler(CommandHandler("summarize", cmd_summarize))
    app.add_handler(CommandHandler("code",      cmd_code))
    app.add_handler(CommandHandler("stats",     cmd_stats))
    app.add_handler(CommandHandler("admin",     cmd_admin))
    app.add_handler(CallbackQueryHandler(cb_role,  pattern="^role:"))
    app.add_handler(CallbackQueryHandler(cb_model, pattern="^model:"))
    app.add_handler(MessageHandler(filters.VOICE,                   handle_voice))
    app.add_handler(MessageHandler(filters.PHOTO,                   handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL,            handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    logger.info("🤖 Бот запущен. Ctrl+C для остановки.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    asyncio.set_event_loop(asyncio.new_event_loop())
    main()
