from __future__ import annotations

import os
from importlib.util import find_spec
from pathlib import Path

# ------------------------------------------------------------
# BASE DIRECTORY
# ------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------
# HELPERS
# ------------------------------------------------------------
def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------
# CORE / SECURITY
# ------------------------------------------------------------
SECRET_KEY = os.getenv(
    "DJANGO_SECRET_KEY",
    "__$1ud47e&nyso5h5o3fwnqu4+hfqcply9h$k*h2s34)hn5@nc",
)

DEBUG = env_bool("DJANGO_DEBUG", True)
ENABLE_DEBUG_TOOLBAR = env_bool("ENABLE_DEBUG_TOOLBAR", False)

ALLOWED_HOSTS = env_list(
    "DJANGO_ALLOWED_HOSTS",
    "localhost,127.0.0.1,spoilable-wrathfully-justus.ngrok-free.dev",
)

CSRF_TRUSTED_ORIGINS = env_list(
    "DJANGO_CSRF_TRUSTED_ORIGINS",
    "http://127.0.0.1:8000,http://localhost:8000,https://spoilable-wrathfully-justus.ngrok-free.dev",
)

CSRF_COOKIE_SECURE = env_bool("DJANGO_CSRF_COOKIE_SECURE", False)
SESSION_COOKIE_SECURE = env_bool("DJANGO_SESSION_COOKIE_SECURE", False)
SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", False)

SESSION_COOKIE_SAMESITE = os.getenv("DJANGO_SESSION_COOKIE_SAMESITE", "Lax")
CSRF_COOKIE_SAMESITE = os.getenv("DJANGO_CSRF_COOKIE_SAMESITE", "Lax")

USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

SCHOOL_OFFICIAL_NAME = os.getenv(
    "SCHOOL_OFFICIAL_NAME",
    "VICTORY ENGLISH MEDIUM PRE & PRIMARY SCHOOL",
)
SCHOOL_SHORT_NAME = os.getenv("SCHOOL_SHORT_NAME", "ELEMENTS")
SITE_BASE_URL = os.getenv("SITE_BASE_URL", "http://127.0.0.1:8000")


# ------------------------------------------------------------
# BEEM / SMS
# ------------------------------------------------------------
BEEM_API_KEY = os.getenv("BEEM_API_KEY", "93465cf26c024566")
BEEM_SECRET_KEY = os.getenv(
    "BEEM_SECRET_KEY",
    "MWQ2NTg5MGQzNDkwOGM4NjFjZmZiNjJjYjA4ZjA3MTBjZGI4Zjg3NjdkYThmZjIxZGU1OTcyMDQ4MjJiMDJlYw==",
)
BEEM_SOURCE_ADDR = os.getenv("BEEM_SOURCE_ADDR", "ST.TH-AVILA")

SMS_DEFAULT_COUNTRY_PREFIX = os.getenv("SMS_DEFAULT_COUNTRY_PREFIX", "255")
SMS_NOTIFY_ONLY_ASSIGNED = env_bool("SMS_NOTIFY_ONLY_ASSIGNED", True)
SMS_NOTIFY_SCHEME_CHANGES = env_bool("SMS_NOTIFY_SCHEME_CHANGES", True)


# ------------------------------------------------------------
# APPLICATIONS
# ------------------------------------------------------------
DJANGO_APPS = [
     "daphne",
    "django.contrib.auth",
    "django.contrib.admin",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
]

THIRD_PARTY_APPS = [
    "channels",
    "widget_tweaks",
    "crispy_forms",
    "crispy_bootstrap5",
    "bootstrap5",
    "django_filters",
    "rest_framework",
]

if DEBUG and ENABLE_DEBUG_TOOLBAR:
    THIRD_PARTY_APPS.append("debug_toolbar")

LOCAL_APPS = [
    "apps.finance.apps.FinanceConfig",
    "academic.apps.AcademicConfig",
    "apps.corecode",
    "apps.students",
    "apps.staffs",
    "alevel_students",
    "alevel_results",
    "event",
    "apps.result",
    "school_properties",
    "non_staffs",
    "attendace",
    "library",
    "dashboard",
    "accounts",
    "parents.apps.ParentsConfig",
    "bursor",
    "teachers",
    "headteacher",
    "expenditures",
    "sms",
    "mtaa",
    "content",
    "location",
    "duty",
    "meetings",
    "secretary",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS


# ------------------------------------------------------------
# MIDDLEWARE
# ------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "bursor.middleware.BursorFinanceRedirectMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.corecode.middleware.SiteWideConfigs",
]

if DEBUG and ENABLE_DEBUG_TOOLBAR:
    MIDDLEWARE.insert(1, "debug_toolbar.middleware.DebugToolbarMiddleware")

ROOT_URLCONF = "school_app.urls"
WSGI_APPLICATION = "school_app.wsgi.application"
ASGI_APPLICATION = "school_app.asgi.application"

INTERNAL_IPS = [
    "127.0.0.1",
    "localhost",
]


# ------------------------------------------------------------
# TEMPLATES
# ------------------------------------------------------------
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [
            BASE_DIR / "templates",
            BASE_DIR / "academic" / "templates",
        ],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.corecode.context_processors.site_defaults",
                "parents.context_processors.parent_portal",
                "expenditures.context_processors.approvals_counts",
            ],
        },
    },
]


# ------------------------------------------------------------
# DATABASE
# ------------------------------------------------------------
DATABASE_ENGINE = os.getenv("DB_ENGINE", "sqlite").strip().lower()

if DATABASE_ENGINE == "postgres":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("DB_NAME", "school_app"),
            "USER": os.getenv("DB_USER", "postgres"),
            "PASSWORD": os.getenv("DB_PASSWORD", ""),
            "HOST": os.getenv("DB_HOST", "127.0.0.1"),
            "PORT": os.getenv("DB_PORT", "5432"),
            "CONN_MAX_AGE": env_int("DB_CONN_MAX_AGE", 60),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / os.getenv("SQLITE_NAME", "db.sqlite3"),
        }
    }


# ------------------------------------------------------------
# AUTHENTICATION
# ------------------------------------------------------------
AUTH_USER_MODEL = "accounts.CustomUser"

AUTHENTICATION_BACKENDS = [
    "accounts.backends.ParentUserBackend",
    "django.contrib.auth.backends.ModelBackend",
]

LOGIN_URL = "portal-login"
LOGIN_REDIRECT_URL = "/home/"
LOGOUT_REDIRECT_URL = "/login/"


# ------------------------------------------------------------
# PASSWORD VALIDATION
# ------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# ------------------------------------------------------------
# TIME / LANGUAGE / I18N
# ------------------------------------------------------------
LANGUAGE_CODE = os.getenv("DJANGO_LANGUAGE_CODE", "sw")

LANGUAGES = [
    ("en", "English"),
    ("es", "Spanish"),
    ("fr", "French"),
    ("sw", "Kiswahili"),
]

LOCALE_PATHS = [BASE_DIR / "locale"]

TIME_ZONE = "Africa/Dar_es_Salaam"
USE_I18N = True
USE_L10N = False
USE_TZ = True

TIME_FORMAT = "H:i"
DATE_FORMAT = "d/m/Y"
DATETIME_FORMAT = "d/m/Y H:i"


# ------------------------------------------------------------
# STATIC / MEDIA
# ------------------------------------------------------------
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

STATICFILES_FINDERS = [
    "django.contrib.staticfiles.finders.FileSystemFinder",
    "django.contrib.staticfiles.finders.AppDirectoriesFinder",
]

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.AutoField"


# ------------------------------------------------------------
# SESSIONS
# ------------------------------------------------------------
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = env_int("SESSION_COOKIE_AGE", 10800)


# ------------------------------------------------------------
# CRISPY FORMS / BOOTSTRAP
# ------------------------------------------------------------
CRISPY_ALLOWED_TEMPLATE_PACKS = "bootstrap5"
CRISPY_TEMPLATE_PACK = "bootstrap5"


# ------------------------------------------------------------
# DJANGO REST FRAMEWORK
# ------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
    ],
}


# ------------------------------------------------------------
# LOGGING
# ------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {name} {message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "file": {
            "level": "INFO",
            "class": "logging.handlers.TimedRotatingFileHandler",
            "when": "W6",
            "interval": 4,
            "backupCount": 3,
            "encoding": "utf8",
            "filename": str(BASE_DIR / "debug.log"),
            "formatter": "verbose",
        },
        "console": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },
    "loggers": {
        "django": {
            "handlers": ["file", "console"],
            "level": "INFO",
            "propagate": True,
        },
        "parents": {
            "handlers": ["file", "console"],
            "level": "INFO",
            "propagate": False,
        },
        "channels": {
            "handlers": ["file", "console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}


# ------------------------------------------------------------
# LARGE UPLOADS / CHAT ATTACHMENTS
# ------------------------------------------------------------
DATA_UPLOAD_MAX_NUMBER_FIELDS = 200000000
DATA_UPLOAD_MAX_MEMORY_SIZE = 50 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024

PARENTS_CHAT_MAX_UPLOAD_MB = env_int("PARENTS_CHAT_MAX_UPLOAD_MB", 20)
PARENTS_CHAT_MAX_VOICE_NOTE_MB = env_int("PARENTS_CHAT_MAX_VOICE_NOTE_MB", 15)
PARENTS_CHAT_MAX_IMAGE_MB = env_int("PARENTS_CHAT_MAX_IMAGE_MB", 10)
PARENTS_CHAT_MAX_AUDIO_MB = env_int("PARENTS_CHAT_MAX_AUDIO_MB", 20)
PARENTS_CHAT_MAX_PDF_MB = env_int("PARENTS_CHAT_MAX_PDF_MB", 20)


# ------------------------------------------------------------
# CHANNELS / WEBSOCKETS
# ------------------------------------------------------------
REDIS_HOST = os.getenv("REDIS_HOST", "127.0.0.1")
REDIS_PORT = env_int("REDIS_PORT", 6379)

CHANNELS_REDIS_AVAILABLE = find_spec("channels_redis") is not None
USE_REDIS_CHANNEL_LAYER = env_bool("USE_REDIS_CHANNEL_LAYER", False)

if CHANNELS_REDIS_AVAILABLE and USE_REDIS_CHANNEL_LAYER:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [(REDIS_HOST, REDIS_PORT)],
            },
        },
    }
else:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
        },
    }


# ------------------------------------------------------------
# EMAIL
# ------------------------------------------------------------
EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend"
    if DEBUG
    else "django.core.mail.backends.smtp.EmailBackend",
)
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = env_int("EMAIL_PORT", 25)
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", False)
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", False)
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "noreply@school.local")


# ------------------------------------------------------------
# SECURITY / CLICKJACKING
# ------------------------------------------------------------
X_FRAME_OPTIONS = "SAMEORIGIN"
SECURE_CONTENT_TYPE_NOSNIFF = env_bool("SECURE_CONTENT_TYPE_NOSNIFF", True)
SECURE_BROWSER_XSS_FILTER = env_bool("SECURE_BROWSER_XSS_FILTER", False)


# ------------------------------------------------------------
# DEBUG TOOLBAR
# ------------------------------------------------------------
DEBUG_TOOLBAR_CONFIG = {
    "SHOW_TOOLBAR_CALLBACK": lambda request: DEBUG and ENABLE_DEBUG_TOOLBAR,
}