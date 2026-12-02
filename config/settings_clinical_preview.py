"""Vista previa local con datos sintéticos, aislada de la base habitual."""

from .settings import *  # noqa: F403


DEBUG = True
CLINICAL_WORKFLOW_PREVIEW = True
SECRET_KEY = "clinical-workflow-local-preview-not-for-production"
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "testserver"]
CSRF_TRUSTED_ORIGINS = ["http://127.0.0.1:8796", "http://localhost:8796"]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "tmp" / "clinical_workflow_preview.sqlite3",  # noqa: F405
    }
}
SESSION_COOKIE_NAME = "clinical_preview_session"
CSRF_COOKIE_NAME = "clinical_preview_csrf"
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECURE_SSL_REDIRECT = False
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "clinical-preview"}}
MEDIA_ROOT = BASE_DIR / "tmp" / "clinical_preview_media"  # noqa: F405
