import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()

# Finish AI checks that a restart interrupted (runs once, a few seconds after the server starts).
from board.ai import start_startup_recheck  # noqa: E402

start_startup_recheck()
