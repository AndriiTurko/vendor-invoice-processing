"""Settings for the local invoice receiving app."""

import os
from pathlib import Path

from django.core.management.utils import get_random_secret_key

from .parsing import MAX_UPLOAD_BYTES


BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DB = BASE_DIR / "receiving.sqlite3"

SECRET_KEY = get_random_secret_key()
DEBUG = False
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

INSTALLED_APPS = ["receiving"]
MIDDLEWARE = [
    "receiving.middleware.LocalRequestsMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
]
ROOT_URLCONF = "receiving.urls"
WSGI_APPLICATION = "receiving.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
    },
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("RECEIVING_DB") or DEFAULT_DB,
        "OPTIONS": {"timeout": 5, "transaction_mode": "IMMEDIATE"},
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"
USE_TZ = True

DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_UPLOAD_BYTES * 3
DATA_UPLOAD_MAX_NUMBER_FIELDS = 20_000
DATA_UPLOAD_MAX_NUMBER_FILES = 1
