import os
from pathlib import Path
from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def env_list(name, default=None):
    value = os.environ.get(name)
    if not value:
        return default or []
    return [item.strip() for item in value.split(",") if item.strip()]


def env_required(name):
    value = os.environ.get(name)
    if not value:
        raise ImproperlyConfigured(f"La variable de entorno {name} es obligatoria en produccion.")
    return value


def database_from_url(url):
    parsed = urlparse(url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ImproperlyConfigured("DATABASE_URL debe usar postgres:// o postgresql:// en produccion.")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": parsed.path.lstrip("/"),
        "USER": parsed.username or "",
        "PASSWORD": parsed.password or "",
        "HOST": parsed.hostname or "",
        "PORT": str(parsed.port or ""),
    }


DEBUG = env_bool("DEBUG", True)

if DEBUG:
    SECRET_KEY = os.environ.get("SECRET_KEY", "django-insecure-local-dev-key-change-in-production")
else:
    SECRET_KEY = env_required("SECRET_KEY")

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", ["*"] if DEBUG else [])
if not DEBUG and not ALLOWED_HOSTS:
    raise ImproperlyConfigured("ALLOWED_HOSTS debe configurarse cuando DEBUG=False.")

CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")
ENABLE_DJANGO_ADMIN = env_bool("ENABLE_DJANGO_ADMIN", DEBUG)
DJANGO_ADMIN_PATH = os.environ.get("DJANGO_ADMIN_PATH", "admin/" if DEBUG else "interno-admin/")
LOGIN_THROTTLE_LIMIT = int(os.environ.get("LOGIN_THROTTLE_LIMIT", "5"))
LOGIN_THROTTLE_WINDOW_SECONDS = int(os.environ.get("LOGIN_THROTTLE_WINDOW_SECONDS", "900"))
# Additive clinical native API. Existing web/PWA routes keep their own guards.
CLINICA_NATIVE_API_ENABLED = env_bool("CLINICA_NATIVE_API_ENABLED", False)
CLINICA_NATIVE_WRITES_ENABLED = env_bool("CLINICA_NATIVE_WRITES_ENABLED", False)


# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'core',
    'facturacion',
    'contabilidad',
    'rrhh',
    'crm',
    'clinica',
    'tecnicentro',
    'onix_mobile',
    'mero',
    'django.contrib.humanize',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'core.middleware.AuditoriaRequestMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'core.middleware.EmpresaAccessMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

CSRF_FAILURE_VIEW = 'core.views.csrf_failure'

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.erp_access',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'


database_url = os.environ.get("DATABASE_URL")
if database_url:
    DATABASES = {"default": database_from_url(database_url)}
elif os.environ.get("POSTGRES_DB"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("POSTGRES_DB"),
            "USER": os.environ.get("POSTGRES_USER", ""),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", ""),
            "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

if not DEBUG and DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    raise ImproperlyConfigured("Produccion requiere PostgreSQL. Configura DATABASE_URL o POSTGRES_DB.")


# Password validation
# https://docs.djangoproject.com/en/6.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/6.0/topics/i18n/

LANGUAGE_CODE = os.environ.get("LANGUAGE_CODE", "en-us")

TIME_ZONE = os.environ.get("TIME_ZONE", "America/Tegucigalpa")

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.0/howto/static-files/

STATIC_URL = os.environ.get("STATIC_URL", "/static/")
STATIC_ROOT = BASE_DIR / "staticfiles"
AUTH_USER_MODEL = 'core.Usuario'
AUTHENTICATION_BACKENDS = [
    "core.auth_backends.EmailOrUsernameBackend",
]
# Las vistas protegidas que pierden la sesion deben volver al acceso publico
# del ERP. Django usa /accounts/login/ por defecto, pero esa ruta no existe en
# esta aplicacion.
LOGIN_URL = "/acceso/"

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
# MEDIA FILES (logos, uploads, etc)

MEDIA_URL = os.environ.get("MEDIA_URL", "/media/")
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", BASE_DIR / "media"))


EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", False)
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", not EMAIL_USE_SSL)
if EMAIL_USE_TLS and EMAIL_USE_SSL:
    raise ImproperlyConfigured("Configura solo EMAIL_USE_TLS o EMAIL_USE_SSL, no ambas opciones.")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "465" if EMAIL_USE_SSL else "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_TIMEOUT = int(os.environ.get("EMAIL_TIMEOUT", "20"))
# Email
# In local development we keep console as fallback, but automatically switch to
# SMTP when host credentials are configured.
EMAIL_BACKEND = os.environ.get(
    "EMAIL_BACKEND",
    "django.core.mail.backends.smtp.EmailBackend"
    if EMAIL_HOST
    else "django.core.mail.backends.console.EmailBackend"
    if DEBUG
    else "django.core.mail.backends.smtp.EmailBackend",
)
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER or "no-reply@dvsolutions.local")
ACCESS_PUBLIC_BASE_URL = os.environ.get("ACCESS_PUBLIC_BASE_URL", "").strip().rstrip("/")
if ACCESS_PUBLIC_BASE_URL:
    access_url = urlparse(ACCESS_PUBLIC_BASE_URL)
    if (
        access_url.scheme not in {"http", "https"}
        or not access_url.hostname
        or access_url.username is not None
        or access_url.password is not None
        or access_url.path
        or access_url.query
        or access_url.fragment
        or (not DEBUG and access_url.scheme != "https")
    ):
        raise ImproperlyConfigured("ACCESS_PUBLIC_BASE_URL debe ser el origen publico del ERP, con HTTPS en produccion.")
COMMERCIAL_REQUEST_RECIPIENTS = env_list("COMMERCIAL_REQUEST_RECIPIENTS", ["dv.solutionshn@gmail.com"])
PUBLIC_WHATSAPP_NUMBER = os.environ.get("PUBLIC_WHATSAPP_NUMBER", "")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "https://dvsolutionshn.com").rstrip("/")

# Meta Embedded Signup (WhatsApp Business App + Cloud API coexistence).
# The app secret must only exist in the server environment.
META_WHATSAPP_APP_ID = os.environ.get("META_WHATSAPP_APP_ID", "1247884751184656").strip()
META_WHATSAPP_CONFIG_ID = os.environ.get("META_WHATSAPP_CONFIG_ID", "1785228876001463").strip()
META_WHATSAPP_APP_SECRET = os.environ.get("META_WHATSAPP_APP_SECRET", "").strip()
META_WHATSAPP_GRAPH_VERSION = os.environ.get("META_WHATSAPP_GRAPH_VERSION", "v23.0").strip()


# Onix (OpenAI). Without a key the ERP keeps the local guided assistant.
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
ONIX_ENABLED = env_bool("ONIX_ENABLED", bool(OPENAI_API_KEY))
ONIX_ALLOWED_COMPANY_SLUGS = env_list("ONIX_ALLOWED_COMPANY_SLUGS", ["demo_1"])
ONIX_TRIAL_MODE = env_bool("ONIX_TRIAL_MODE", True)
ONIX_TRIAL_MONTHLY_TOKEN_LIMIT = int(os.environ.get("ONIX_TRIAL_MONTHLY_TOKEN_LIMIT", "100000"))
ONIX_MODEL = os.environ.get("ONIX_MODEL", "gpt-5.6-luna").strip()
ONIX_REASONING_EFFORT = os.environ.get("ONIX_REASONING_EFFORT", "low").strip()
ONIX_TIMEOUT_SECONDS = int(os.environ.get("ONIX_TIMEOUT_SECONDS", "45"))
ONIX_MAX_HISTORY_MESSAGES = int(os.environ.get("ONIX_MAX_HISTORY_MESSAGES", "12"))
ONIX_MAX_TOOL_ROUNDS = int(os.environ.get("ONIX_MAX_TOOL_ROUNDS", "4"))
# Defaults correspond to GPT-5.6 Luna and can be updated without changing code.
ONIX_INPUT_PRICE_PER_MTOK = os.environ.get("ONIX_INPUT_PRICE_PER_MTOK", "0.20")
ONIX_CACHED_INPUT_PRICE_PER_MTOK = os.environ.get("ONIX_CACHED_INPUT_PRICE_PER_MTOK", "0.02")
ONIX_OUTPUT_PRICE_PER_MTOK = os.environ.get("ONIX_OUTPUT_PRICE_PER_MTOK", "1.20")
ONIX_MOBILE_TOKEN_DAYS = int(os.environ.get("ONIX_MOBILE_TOKEN_DAYS", "30"))
ONIX_MOBILE_MAX_SESSIONS_PER_USER = int(os.environ.get("ONIX_MOBILE_MAX_SESSIONS_PER_USER", "5"))
ONIX_MOBILE_LOGIN_MAX_ATTEMPTS = int(os.environ.get("ONIX_MOBILE_LOGIN_MAX_ATTEMPTS", "5"))
ONIX_MOBILE_LOGIN_WINDOW_SECONDS = int(os.environ.get("ONIX_MOBILE_LOGIN_WINDOW_SECONDS", "900"))
ONIX_MOBILE_MAX_BODY_BYTES = int(os.environ.get("ONIX_MOBILE_MAX_BODY_BYTES", "65536"))
ONIX_CONNECTION_ENCRYPTION_KEY = os.environ.get("ONIX_CONNECTION_ENCRYPTION_KEY", "").strip()
ONIX_GOOGLE_CLIENT_ID = os.environ.get("ONIX_GOOGLE_CLIENT_ID", "").strip()
ONIX_GOOGLE_CLIENT_SECRET = os.environ.get("ONIX_GOOGLE_CLIENT_SECRET", "").strip()
ONIX_GOOGLE_REDIRECT_URI = os.environ.get("ONIX_GOOGLE_REDIRECT_URI", "").strip()
ONIX_GOOGLE_SCOPES = env_list(
    "ONIX_GOOGLE_SCOPES",
    [
        "openid",
        "email",
        "profile",
        "https://www.googleapis.com/auth/calendar.events",
    ],
)
ONIX_WHATSAPP_ENABLED = env_bool("ONIX_WHATSAPP_ENABLED", False)


# Cache
CACHES = {
    "default": {
        "BACKEND": os.environ.get(
            "CACHE_BACKEND",
            "django.core.cache.backends.locmem.LocMemCache",
        ),
        "LOCATION": os.environ.get("CACHE_LOCATION", "dvsolutions-default-cache"),
    }
}


# Production security. These defaults activate automatically with DEBUG=False.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", not DEBUG)
SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", not DEBUG)
SESSION_COOKIE_HTTPONLY = env_bool("SESSION_COOKIE_HTTPONLY", True)
SESSION_COOKIE_SAMESITE = os.environ.get("SESSION_COOKIE_SAMESITE", "Lax")
CSRF_COOKIE_SECURE = env_bool("CSRF_COOKIE_SECURE", not DEBUG)
CSRF_COOKIE_SAMESITE = os.environ.get("CSRF_COOKIE_SAMESITE", "Lax")
SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", "0" if DEBUG else "31536000"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", not DEBUG)
SECURE_HSTS_PRELOAD = env_bool("SECURE_HSTS_PRELOAD", False)
SECURE_CONTENT_TYPE_NOSNIFF = env_bool("SECURE_CONTENT_TYPE_NOSNIFF", True)
SECURE_REFERRER_POLICY = os.environ.get("SECURE_REFERRER_POLICY", "strict-origin-when-cross-origin")
SECURE_CROSS_ORIGIN_OPENER_POLICY = os.environ.get("SECURE_CROSS_ORIGIN_OPENER_POLICY", "same-origin")
DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get("DATA_UPLOAD_MAX_MEMORY_SIZE", str(10 * 1024 * 1024)))
FILE_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get("FILE_UPLOAD_MAX_MEMORY_SIZE", str(10 * 1024 * 1024)))
# El ERP usa iframes del mismo dominio para flujos internos como registrar y
# editar pagos. SAMEORIGIN mantiene bloqueado el embedding desde sitios externos
# y coincide con el encabezado configurado en nginx.
X_FRAME_OPTIONS = "SAMEORIGIN"

# Diagnóstico de autenticación: resultados y referencias anónimas, sin credenciales.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "login_diagnostics": {
            "format": "%(asctime)s %(levelname)s %(name)s pid=%(process)d %(message)s",
        },
    },
    "handlers": {
        "login_diagnostics": {
            "class": "logging.StreamHandler",
            "formatter": "login_diagnostics",
        },
    },
    "loggers": {
        "core.auth_backends": {
            "handlers": ["login_diagnostics"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
