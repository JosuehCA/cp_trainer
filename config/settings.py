import os
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv()

SECRET_KEY = os.environ.get("SECRET_KEY", "dev-insecure-cp-trainer-key")
DEBUG = os.environ.get("DEBUG", "true").lower() in {"1", "true", "yes", "on"}
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",")
    if host.strip()
]

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "trainer",
    "club_admin",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

def _env_positive_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _build_database_config(database_url: str, *, debug: bool) -> dict:
    cleaned_url = (database_url or "").strip()
    if not cleaned_url:
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }

    # Django's psycopg3 pool requires CONN_MAX_AGE=0; CONN_HEALTH_CHECKS recovers
    # cleanly from Supavisor/Cloud Run idle socket drops, and disabling server-side
    # cursors keeps compatibility with Supabase Supavisor Transaction Pooler (6543).
    db_config = dj_database_url.parse(
        cleaned_url,
        conn_max_age=0,
        conn_health_checks=True,
        disable_server_side_cursors=True,
        ssl_require=not debug,
    )
    if db_config.get("ENGINE") == "django.db.backends.postgresql":
        options = dict(db_config.get("OPTIONS") or {})
        options["pool"] = {
            "min_size": 0,
            "max_size": _env_positive_int("DB_POOL_MAX_SIZE", 6, minimum=1),
            "max_idle": _env_positive_int("DB_POOL_MAX_IDLE", 60, minimum=10),
            "max_lifetime": _env_positive_int("DB_POOL_MAX_LIFETIME", 300, minimum=30),
            "timeout": 10,
        }
        db_config["OPTIONS"] = options
    return db_config


DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DATABASES = {"default": _build_database_config(DATABASE_URL, debug=DEBUG)}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
WHITENOISE_USE_FINDERS = DEBUG
WHITENOISE_AUTOREFRESH = DEBUG
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        ),
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Authentication & zero-DB cookie sessions/messages (Supabase 0.5 GB friendly)
AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 14
SESSION_COOKIE_SECURE = (
    os.environ.get("SESSION_COOKIE_SECURE", str(not DEBUG)).lower()
    in {"1", "true", "yes", "on"}
)
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = (
    os.environ.get("CSRF_COOKIE_SECURE", str(not DEBUG)).lower()
    in {"1", "true", "yes", "on"}
)
MESSAGE_STORAGE = "django.contrib.messages.storage.cookie.CookieStorage"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# CP Trainer configuration
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-5.6-terra").strip() or "gpt-5.6-terra"
OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL", "").strip() or None
OPENAI_REASONING_EFFORT_LAZY = (
    os.environ.get("OPENAI_REASONING_EFFORT_LAZY", "low").strip() or "low"
)
OPENAI_REASONING_EFFORT_COACH = (
    os.environ.get("OPENAI_REASONING_EFFORT_COACH", "medium").strip() or "medium"
)
DAILY_AI_BUDGET = int(os.environ.get("DAILY_AI_BUDGET", "900"))
CLIENT_AI_LIMIT_PER_MIN = int(os.environ.get("CLIENT_AI_LIMIT_PER_MIN", "12"))
IP_AI_LIMIT_PER_MIN = int(os.environ.get("IP_AI_LIMIT_PER_MIN", "240"))
AI_MAX_CONCURRENCY = int(os.environ.get("AI_MAX_CONCURRENCY", "4"))
AI_TIMEOUT_SECONDS = float(os.environ.get("AI_TIMEOUT_SECONDS", "20"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {
            "format": "%(asctime)s %(levelname)s %(name)s: %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },
    "loggers": {
        "trainer": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": True,
        },
    },
}
