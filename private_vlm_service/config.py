from pathlib import Path
import os

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("VLM_DATA_DIR", str(ROOT / "data")))
UPLOAD_DIR = DATA_DIR / "uploads"
DATABASE_URL = os.getenv("VLM_DATABASE_URL", f"sqlite+aiosqlite:///{DATA_DIR / 'vlm.sqlite3'}")
AUTH_COOKIE = os.getenv("VLM_AUTH_COOKIE", "private_vlm_session")
SESSION_HOURS = int(os.getenv("VLM_SESSION_HOURS", "24"))
LOGIN_TOKEN_TTL_MINUTES = int(os.getenv("AUTH_LOGIN_TOKEN_TTL_MINUTES", "15"))
AUTH_PUBLIC_BASE_URL = os.getenv("AUTH_PUBLIC_BASE_URL", "").strip().rstrip("/")
AUTH_COOKIE_SECURE = os.getenv("AUTH_COOKIE_SECURE", "false").lower() in {
    "1",
    "true",
    "yes",
}
MAX_UPLOAD_MB = int(os.getenv("VLM_MAX_UPLOAD_MB", "200"))
OCR_URL = os.getenv("OCR_URL", "http://127.0.0.1:8055/ocr").strip()
OCR_TIMEOUT_SECONDS = float(os.getenv("OCR_TIMEOUT_SECONDS", "180"))
OCR_PDF_MAX_PAGES = max(1, int(os.getenv("OCR_PDF_MAX_PAGES", "200")))
OCR_PDF_RENDER_DPI = max(96, int(os.getenv("OCR_PDF_RENDER_DPI", "180")))
OCR_TEXT_MAX_CHARS = max(
    10_000, int(os.getenv("OCR_TEXT_MAX_CHARS", "1000000"))
)
VLM_BASE_URL = os.getenv("VLM_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
VLM_API_KEY = os.getenv("VLM_API_KEY", "local")
VLM_DEFAULT_MODEL = os.getenv("VLM_DEFAULT_MODEL", "qwen3_vl_8b").strip()
DEEPSEEK_ENABLED = os.getenv("DEEPSEEK_ENABLED", "false").lower() in {
    "1",
    "true",
    "yes",
}
DEEPSEEK_BASE_URL = os.getenv(
    "DEEPSEEK_BASE_URL", "https://api.deepseek.com"
).rstrip("/")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_FLASH_MODEL = os.getenv(
    "DEEPSEEK_FLASH_MODEL", "deepseek-v4-flash"
).strip()
DEEPSEEK_PRO_MODEL = os.getenv(
    "DEEPSEEK_PRO_MODEL", "deepseek-v4-pro"
).strip()
VLM_CHUNK_TEXT_CHARS = max(
    8_000, int(os.getenv("VLM_CHUNK_TEXT_CHARS", "24000"))
)
VLM_CHUNK_MAX_PAGES = max(1, int(os.getenv("VLM_CHUNK_MAX_PAGES", "8")))
VLM_FULL_CHUNK_MAX_PAGES = max(
    1, int(os.getenv("VLM_FULL_CHUNK_MAX_PAGES", "2"))
)
VLM_FULL_CHUNK_TEXT_CHARS = max(
    8_000, int(os.getenv("VLM_FULL_CHUNK_TEXT_CHARS", "16000"))
)
VLM_IMAGES_PER_CHUNK = max(0, int(os.getenv("VLM_IMAGES_PER_CHUNK", "2")))
VLM_CHUNK_MAX_TOKENS = max(
    512, int(os.getenv("VLM_CHUNK_MAX_TOKENS", "3000"))
)
VLM_FINAL_MAX_TOKENS = max(
    512, int(os.getenv("VLM_FINAL_MAX_TOKENS", "4000"))
)
VLM_FINAL_PART_CHARS = max(
    2_000, int(os.getenv("VLM_FINAL_PART_CHARS", "6000"))
)
VLM_MAX_TOKEN_CONTINUATIONS = max(
    0, int(os.getenv("VLM_MAX_TOKEN_CONTINUATIONS", "2"))
)
VLM_PDF_RENDER_DPI = max(96, int(os.getenv("VLM_PDF_RENDER_DPI", "120")))
VLM_CHAT_HISTORY_MESSAGES = max(
    2, int(os.getenv("VLM_CHAT_HISTORY_MESSAGES", "8"))
)
VLM_CHAT_DOCUMENT_CHARS = max(
    8_000, int(os.getenv("VLM_CHAT_DOCUMENT_CHARS", "32000"))
)
VLM_CHAT_HISTORY_ITEM_CHARS = max(
    500, int(os.getenv("VLM_CHAT_HISTORY_ITEM_CHARS", "4000"))
)
VLM_LOCAL_CAPACITY = max(1, int(os.getenv("VLM_LOCAL_CAPACITY", "2")))
VLM_CLOUD_MAX_IN_FLIGHT = max(
    1, int(os.getenv("VLM_CLOUD_MAX_IN_FLIGHT", "4"))
)
VLM_PER_USER_MAX_IN_FLIGHT = max(
    1, int(os.getenv("VLM_PER_USER_MAX_IN_FLIGHT", "1"))
)
VLM_OCR_MAX_IN_FLIGHT = max(
    1, int(os.getenv("VLM_OCR_MAX_IN_FLIGHT", "2"))
)
VLM_OCR_PER_USER_MAX_IN_FLIGHT = max(
    1, int(os.getenv("VLM_OCR_PER_USER_MAX_IN_FLIGHT", "1"))
)
VLM_OCR_TIMEOUT_SECONDS = max(
    300, int(os.getenv("VLM_OCR_TIMEOUT_SECONDS", "7200"))
)
VLM_OCR_MAX_ATTEMPTS = max(
    1, int(os.getenv("VLM_OCR_MAX_ATTEMPTS", "2"))
)
VLM_JOB_TIMEOUT_SECONDS = max(
    300, int(os.getenv("VLM_JOB_TIMEOUT_SECONDS", "10800"))
)
VLM_JOB_MAX_ATTEMPTS = max(1, int(os.getenv("VLM_JOB_MAX_ATTEMPTS", "2")))
VLM_JOB_EMAIL_NOTIFICATIONS = os.getenv(
    "VLM_JOB_EMAIL_NOTIFICATIONS", "true"
).lower() in {"1", "true", "yes"}
VLM_JOB_EMAIL_SUBJECT = os.getenv(
    "VLM_JOB_EMAIL_SUBJECT", "Private VLM: обработка документа завершена"
)
VLM_CHUNK_RETRIES = max(0, int(os.getenv("VLM_CHUNK_RETRIES", "1")))
ACTIVE_USER_MINUTES = max(1, int(os.getenv("VLM_ACTIVE_USER_MINUTES", "5")))

MODEL_REGISTRY = {
    "qwen3_vl_8b": {
        "label": "Qwen3-VL 8B Instruct",
        "description": "Локальная мультимодальная модель для OCR и изображений страниц.",
        "provider": "ollama",
        "model": "qwen3-vl:8b-instruct",
        "base_url": VLM_BASE_URL,
        "api_key": VLM_API_KEY,
        "vision": True,
        "cloud": False,
        "enabled": True,
        "chunk_max_tokens": 1600,
        "final_max_tokens": 2200,
        "chat_max_tokens": 1000,
    },
    "gemma4_e2b": {
        "label": "Gemma 4 E2B IT",
        "description": "Компактная локальная мультимодальная модель.",
        "provider": "ollama",
        "model": "gemma4:e2b-it-qat",
        "base_url": VLM_BASE_URL,
        "api_key": VLM_API_KEY,
        "vision": True,
        "cloud": False,
        "enabled": True,
        "chunk_max_tokens": 1200,
        "final_max_tokens": 1800,
        "chat_max_tokens": 900,
    },
    "qwen3_4b": {
        "label": "Qwen3 4B Instruct",
        "description": "Локальная текстовая модель; получает распознанный OCR-текст.",
        "provider": "ollama",
        "model": "qwen3:4b-instruct",
        "base_url": VLM_BASE_URL,
        "api_key": VLM_API_KEY,
        "vision": False,
        "cloud": False,
        "enabled": True,
        "chunk_max_tokens": 1800,
        "final_max_tokens": 2200,
        "chat_max_tokens": 1200,
    },
    "phi4_mini": {
        "label": "Phi-4 Mini Instruct (Q4_K_M)",
        "description": "Локальная текстовая модель для проверки и логических задач.",
        "provider": "ollama",
        "model": "phi4-mini:3.8b-q4_K_M",
        "base_url": VLM_BASE_URL,
        "api_key": VLM_API_KEY,
        "vision": False,
        "cloud": False,
        "enabled": True,
        "chunk_max_tokens": 1000,
        "final_max_tokens": 1500,
        "chat_max_tokens": 800,
    },
    "qwen15_4b_chat": {
        "label": "Qwen 1.5 4B Chat",
        "description": "Старая локальная текстовая модель для некоммерческих сравнительных тестов.",
        "provider": "ollama",
        "model": "qwen1.5-4b-chat-fixed",
        "base_url": VLM_BASE_URL,
        "api_key": VLM_API_KEY,
        "vision": False,
        "cloud": False,
        "enabled": True,
        "chunk_max_tokens": 900,
        "final_max_tokens": 1300,
        "chat_max_tokens": 700,
    },
    "deepseek_v4_flash": {
        "label": "DeepSeek V4 Flash",
        "description": "Облачная быстрая модель; во внешний API передается OCR-текст.",
        "provider": "deepseek",
        "model": DEEPSEEK_FLASH_MODEL,
        "base_url": DEEPSEEK_BASE_URL,
        "api_key": DEEPSEEK_API_KEY,
        "vision": False,
        "cloud": True,
        "enabled": DEEPSEEK_ENABLED and bool(DEEPSEEK_API_KEY),
        "chunk_max_tokens": 1500,
        "final_max_tokens": 2000,
        "chat_max_tokens": 1000,
    },
    "deepseek_v4_pro": {
        "label": "DeepSeek V4 Pro",
        "description": "Облачная модель повышенного качества; передает OCR-текст наружу.",
        "provider": "deepseek",
        "model": DEEPSEEK_PRO_MODEL,
        "base_url": DEEPSEEK_BASE_URL,
        "api_key": DEEPSEEK_API_KEY,
        "vision": False,
        "cloud": True,
        "enabled": DEEPSEEK_ENABLED and bool(DEEPSEEK_API_KEY),
        "chunk_max_tokens": 1800,
        "final_max_tokens": 2400,
        "chat_max_tokens": 1200,
    },
}

AVAILABLE_MODELS = {
    key: value for key, value in MODEL_REGISTRY.items() if value["enabled"]
}
if VLM_DEFAULT_MODEL not in AVAILABLE_MODELS:
    VLM_DEFAULT_MODEL = "qwen3_vl_8b"


def get_model_config(model_key: str) -> dict[str, object]:
    model = AVAILABLE_MODELS.get(model_key)
    if model is None:
        raise ValueError("Выбранная модель недоступна")
    return model


def model_label(model_key: str | None) -> str:
    model = MODEL_REGISTRY.get(model_key or "")
    return str(model["label"]) if model else "Модель не указана"
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USER)
SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "false").lower() in {"1", "true", "yes"}
SMTP_USE_SSL = os.getenv("SMTP_USE_SSL", "false").lower() in {"1", "true", "yes"}
AUTH_EMAIL_SUBJECT = os.getenv(
    "AUTH_EMAIL_SUBJECT", "Ссылка для входа в Private VLM"
)
ALLOWED_EMAIL_DOMAINS = {
    item.strip().lower()
    for item in os.getenv("AUTH_EMAIL_DOMAINS", "").split(",")
    if item.strip()
}

PROMPT_DEFINITIONS = {
    "document": {
        "label": "Анализ документа",
        "description": "Назначение, структура, ключевые факты и спорные места.",
        "prompt": "Проанализируй документ целиком. Верни назначение, ключевые сведения, технические данные, таблицы и неоднозначные места. Не выдумывай данные; опирайся только на документ и OCR.",
    },
    "extract": {
        "label": "Извлечение данных",
        "description": "Факты, таблицы, марки, количества, размеры и единицы измерения.",
        "prompt": "Извлеки все существенные данные: реквизиты, марки, обозначения, таблицы, материалы, изделия, количества, размеры, площади, массы, единицы измерения, примечания и нормативные ссылки. Не объединяй похожие строки. Сомнительные поля помечай как требующие проверки.",
    },
    "summary": {
        "label": "Краткое резюме",
        "description": "Краткая выжимка содержания, решений, чисел и вопросов.",
        "prompt": "Составь краткое информативное резюме: назначение документа, ключевые решения, важные числа, марки, ограничения, риски и вопросы для проверки. Не добавляй сведения, которых нет в документе.",
    },
    "technical_review": {
        "label": "Техническая проверка",
        "description": "Несоответствия, пропуски и несостыковки в таблицах и обозначениях.",
        "prompt": "Проведи техническую проверку документа. Сопоставь заголовки, таблицы, обозначения, количества, размеры, единицы измерения и примечания. Раздели результат на проверено, несоответствия, возможные пропуски и вопросы. Не называй ошибкой то, что нельзя подтвердить.",
    },
    "table_extract": {
        "label": "Разбор таблиц",
        "description": "Все читаемые строки и колонки ведомостей без потери порядка.",
        "prompt": "Найди все таблицы и ведомости. Перепиши каждую читаемую строку и колонку в Markdown-таблицу с названием и страницей. Не пропускай и не объединяй похожие строки. Нечитаемые ячейки обозначай как неразборчивые.",
    },
}

SYSTEM_PROMPTS = {key: value["prompt"] for key, value in PROMPT_DEFINITIONS.items()}
ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
