"""Settings for the new Django REST API backend."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("SECRET_KEY", "django-insecure-local-development-only-change-before-deploy")
DEBUG = os.getenv("DEBUG", "True").lower() in {"1", "true", "yes"}
ALLOWED_HOSTS = ['*']
#ALLOWED_HOSTS = ['*', 'crmtest.billiontags.com', 'www.crmtest.billiontags.com', '13.207.237.7']

INSTALLED_APPS = [
    # Django built-ins 
    "django.contrib.admin",       # admin panel
    "django.contrib.auth",        # authentication system
    "django.contrib.contenttypes",
    "django.contrib.sessions",    # session management
    "django.contrib.messages",    # flash message 
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "rest_framework",
    "corsheaders",
    # CRM domain apps (models will be added after the existing schema is mapped).
    "categories.apps.CategoriesConfig",
    "clientrequests.apps.ClientrequestsConfig",
    "company_details.apps.CompanyDetailsConfig",
    "insertion_order.apps.InsertionOrderConfig",
    "invoices.apps.InvoicesConfig",
    "reports.apps.ReportsConfig",
    "accounts.apps.AccountsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "billiontags_crm.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "billiontags_crm.wsgi.application"
ASGI_APPLICATION = "billiontags_crm.asgi.application"

# Use SQLite for a fresh local setup. Set DB_ENGINE to the MySQL backend and
# provide DB_NAME/DB_USER/DB_PASSWORD/DB_HOST/DB_PORT to use MySQL instead.
DB_ENGINE = os.getenv("DB_ENGINE", "django.db.backends.sqlite3")
if DB_ENGINE in {"django.db.backends.mysql", "mysql.connector.django"}:
    DATABASES = {"default": {
        "ENGINE": DB_ENGINE,
        "OPTIONS": {"use_pure": True} if DB_ENGINE == "mysql.connector.django" else {},
        "NAME": os.getenv("DB_NAME", ""),
        "USER": os.getenv("DB_USER", ""),
        "PASSWORD": os.getenv("DB_PASSWORD", ""),
        "HOST": os.getenv("DB_HOST", "localhost"),
        "PORT": os.getenv("DB_PORT", "3306"),
    }}
else:
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / os.getenv("SQLITE_NAME", "db.sqlite3"),
    }}

CORS_ALLOWED_ORIGINS = [origin.strip() for origin in os.getenv(
    "CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
).split(",") if origin.strip()]

CORS_ALLOW_CREDENTIALS = True
CSRF_TRUSTED_ORIGINS = CORS_ALLOWED_ORIGINS

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ],
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = os.getenv("EMAIL_HOST", "smtp.gmail.com")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() == "true"
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER)
CAMPAIGN_REQUEST_NOTIFY_EMAIL = os.getenv("CAMPAIGN_REQUEST_NOTIFY_EMAIL", "")
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"
