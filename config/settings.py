import mimetypes
import os
from pathlib import Path

# Windows can map .js to text/plain via the registry, and browsers refuse to run scripts served that way.
mimetypes.add_type("text/javascript", ".js", True)
mimetypes.add_type("text/css", ".css", True)

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path):
    """Tiny .env reader (KEY=value lines) so you don't need an extra package. Real env vars win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()
            if v and v[0] in "\"'":                     # quoted value: take what's inside the quotes
                v = v[1:].split(v[0], 1)[0]
            else:                                     # unquoted: drop a trailing "  # comment"
                v = v.split(" #", 1)[0].split("\t#", 1)[0].strip()
            if v:                                     # empty (KEY=) means "not set"
                os.environ.setdefault(k.strip(), v)


_load_dotenv(BASE_DIR / ".env")

DEBUG = os.environ.get("DEBUG", "1") == "1"
SECRET_KEY = os.environ.get("SECRET_KEY") or ("dev-only-not-a-real-secret" if DEBUG else None)
if not SECRET_KEY:
    raise RuntimeError("Set SECRET_KEY in the environment (or .env) when DEBUG=0.")
ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1" if DEBUG else "").split(",")
CSRF_TRUSTED_ORIGINS = [o for o in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if o]

INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles", "board",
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
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}
if os.environ.get("DATABASE_URL"):       # production: Postgres (Neon, Supabase, Render, Railway...)
    import dj_database_url
    DATABASES["default"] = dj_database_url.parse(os.environ["DATABASE_URL"], conn_max_age=0)
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
# How many reverse proxies sit in front of the app (Render: 2). Used to find the real client IP.
NUM_PROXIES = int(os.environ.get("NUM_PROXIES", "0"))
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True

# ---- Accounts & security ----
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "/admin/login/"
CSRF_FAILURE_VIEW = "board.views.csrf_failure"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 14        # stay logged in for 14 days
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
# CSRF cookie must stay readable by JS (HttpOnly False) so app.js can echo it in the X-CSRFToken header.
CSRF_COOKIE_HTTPONLY = False
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = os.environ.get("SECURE_SSL_REDIRECT", "1") == "1"
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_HSTS_SECONDS = 3600
    SECURE_CONTENT_TYPE_NOSNIFF = True

MODERATOR_GROUP = "Moderators"      # members of this group (or staff/superusers) are moderators
SIGNUP_MAX_PER_IP_PER_HOUR = int(os.environ.get("SIGNUP_MAX_PER_IP_PER_HOUR", "5"))
LOGIN_MAX_FAILURES = 8              # failed logins per (IP, username) before a temporary lockout
LOGIN_LOCKOUT_SECONDS = 15 * 60

# ---- App tuning knobs (each one is explained in DECISIONS.md) ----
RATE_LIMIT_USER_MAX = 5        # comments per user per window
RATE_LIMIT_IP_MAX = 15         # comments per IP per window (looser: shared networks)
RATE_LIMIT_WINDOW = 60         # seconds
MAX_COMMENT_LENGTH = 2000
AI_FLAG_THRESHOLD = 0.7        # confidence needed before a comment is flagged
AI_TIMEOUT = 8                 # seconds before we give up on the AI check
AI_CHECK_ASYNC = True          # run the check in a background thread
AI_MAX_ATTEMPTS = 3            # tries per comment before it is marked `unchecked`
AI_BACKOFF_SECONDS = 1         # wait before the 2nd try; doubles each time (1 s, 2 s, ...)
AI_MAX_CONCURRENCY = 3         # AI checks talking to the API at the same time
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
SSE_MAX_SECONDS = 120          # server closes the stream; browser auto-reconnects with Last-Event-ID
