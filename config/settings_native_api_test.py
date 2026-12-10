"""Synthetic native API tests only. Never connect to the deployment database."""
from .settings import *  # noqa: F403

DEBUG = True
SECRET_KEY = "native-api-synthetic-tests-not-for-deployment"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
CLINICA_NATIVE_API_ENABLED = True
CLINICA_NATIVE_WRITES_ENABLED = True
ALLOWED_HOSTS = ["testserver", "localhost"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_SSL_REDIRECT = False
TEST_RUNNER = "clinica_native_api.testing.NoNetworkRunner"
