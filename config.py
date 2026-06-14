"""
Загрузка конфигурации из .env файла.
Все настройки меняются только здесь или в .env
"""
import os
from pathlib import Path
from dotenv import load_dotenv

# Загружаем .env из той же папки
load_dotenv(Path(__file__).parent / ".env")


# ─── Обязательные параметры ───────────────────────────
TELEGRAM_TOKEN: str = os.getenv("TELEGRAM_TOKEN", "")
GEMINI_API_KEY: str  = os.getenv("GEMINI_API_KEY", "")

# ─── Настройки диалога ────────────────────────────────
# Сколько пар сообщений (вопрос+ответ) хранить в памяти
MAX_HISTORY: int = int(os.getenv("MAX_HISTORY", "15"))

# Модель по умолчанию: "flash" или "pro"
DEFAULT_MODEL: str = os.getenv("DEFAULT_MODEL", "flash")

# ─── Папка для хранения данных пользователей ──────────
DATA_DIR: str = os.getenv("DATA_DIR", str(Path(__file__).parent / "data"))

# ─── Ограничение доступа ──────────────────────────────
# Оставь пустым "" для открытого доступа.
# Или укажи ID через запятую: "123456789,987654321"
# Узнать свой ID: написать боту @userinfobot
_allowed_raw = os.getenv("ALLOWED_USERS", "")
ALLOWED_USERS: list[int] = (
    [int(x.strip()) for x in _allowed_raw.split(",") if x.strip().isdigit()]
    if _allowed_raw.strip() else []
)

# ─── ID администратора (для команды /admin) ───────────
ADMIN_ID: int = int(os.getenv("ADMIN_ID", "0"))

# ─── Проверка обязательных параметров ─────────────────
if not TELEGRAM_TOKEN:
    raise ValueError(
        "❌ TELEGRAM_TOKEN не задан!\n"
        "Открой файл .env и вставь токен от @BotFather"
    )
if not GEMINI_API_KEY:
    raise ValueError(
        "❌ GEMINI_API_KEY не задан!\n"
        "Открой файл .env и вставь ключ с aistudio.google.com"
    )
