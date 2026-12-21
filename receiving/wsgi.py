"""WSGI entry point for the local reviewer app."""

import os

from django.core.wsgi import get_wsgi_application


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "receiving.settings")
application = get_wsgi_application()
