"""Vercel serverless entrypoint.

Vercel's Python runtime imports this module and looks for a module-level
``app``; a WSGI callable is served directly, so there is no adapter layer and
nothing here that the local ``runserver`` path does not also do.

The project root is put on ``sys.path`` explicitly rather than relied upon:
the function is invoked with this file as the entrypoint, and ``config`` and
``tracker`` live one directory up.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

from django.core.wsgi import get_wsgi_application  # noqa: E402

app = get_wsgi_application()

# Some Vercel Python builds look for `handler` instead. Same object either way.
handler = app
