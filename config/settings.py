"""Django settings for the income & expense tracker.

Secrets and host config come from environment variables so the same file works
for local development and for a real deployment. See .env.example.
"""

import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# Vercel sets these on every build and every invocation. `VERCEL_URL` is the
# host of *this* deployment with no scheme, and it changes on each push, so
# host and CSRF configuration has to be derived rather than written down.
ON_VERCEL = bool(os.environ.get('VERCEL'))
VERCEL_HOSTS = [
    host for host in (
        os.environ.get('VERCEL_URL'),
        os.environ.get('VERCEL_BRANCH_URL'),
        os.environ.get('VERCEL_PROJECT_PRODUCTION_URL'),
    ) if host
]

# Tests run with DEBUG forced off, so DEBUG alone cannot distinguish "running
# the suite" from "serving in production" -- and hashed static filenames need
# `collectstatic` to have run, which is not true in either dev or a test run.
RUNNING_TESTS = 'test' in sys.argv[1:3]


def env_bool(name, default=False):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


def env_list(name, default=()):
    raw = os.environ.get(name)
    if not raw:
        return list(default)
    return [item.strip() for item in raw.split(',') if item.strip()]


# In DEBUG we fall back to a fixed dev key so the app runs with zero setup.
# In production an unset SECRET_KEY is a hard error rather than a silent
# fallback -- a predictable key would let anyone forge session cookies.
#
# The default flips on Vercel: a deployment that forgot to set DJANGO_DEBUG
# must not quietly serve tracebacks and a published dev key to the internet.
DEBUG = env_bool('DJANGO_DEBUG', default=not ON_VERCEL)
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY') or ''
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = 'django-insecure-dev-only-key-do-not-use-in-production'
    else:
        raise RuntimeError(
            'DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is off. '
            'Generate one with: python -c '
            '"import secrets; print(secrets.token_urlsafe(50))"'
        )

# Defaults cover localhost plus any private-network address, so the dev server
# is reachable from a phone on the same Wi-Fi without extra configuration.
ALLOWED_HOSTS = env_list(
    'DJANGO_ALLOWED_HOSTS',
    default=['localhost', '127.0.0.1', '[::1]', '.local'] if DEBUG else [],
)
if DEBUG:
    # Django matches these as exact hosts; a wildcard keeps LAN IPs working
    # whatever address your router hands out.
    ALLOWED_HOSTS.append('*')

# Phone browsers post to the app by IP, and Django checks the Origin header on
# unsafe requests. Without the LAN origin listed, every form submit from the
# phone would fail CSRF verification.
CSRF_TRUSTED_ORIGINS = env_list('DJANGO_CSRF_TRUSTED_ORIGINS')

if ON_VERCEL:
    # Preview deployments get a fresh hostname on every push, so the
    # deployment's own names go in unconditionally and `.vercel.app` covers
    # the ones that do not exist yet. Add a custom domain via
    # DJANGO_ALLOWED_HOSTS -- it is appended to, not replaced.
    ALLOWED_HOSTS += [host for host in VERCEL_HOSTS if host not in ALLOWED_HOSTS]
    if '.vercel.app' not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append('.vercel.app')
    for origin in ['https://*.vercel.app'] + [f'https://{h}' for h in VERCEL_HOSTS]:
        if origin not in CSRF_TRUSTED_ORIGINS:
            CSRF_TRUSTED_ORIGINS.append(origin)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'tracker',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    # Locks down every view by default, so a newly added view cannot ship
    # unauthenticated by accident. Opt out per view with @login_not_required.
    'django.contrib.auth.middleware.LoginRequiredMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                # The AUD -> IDR rate, needed by the rate strip and by the
                # live conversion hint on the amount input.
                'tracker.context.fx',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'

# ------------------------------------------------------------------ database
#
# SQLite by default, so a fresh clone runs with no setup at all. Set
# DATABASE_URL to a Postgres URL (Neon, or anything else) and the same code
# runs there unchanged: every date bucket is a DateField truncation and every
# amount is a Decimal, and both mean the same thing on either backend.
#
# A serverless host cannot keep a SQLite file -- the filesystem is read-only
# and each invocation may be a different machine -- so on Vercel the URL is
# required rather than optional.

SQLITE_DATABASE = {
    'ENGINE': 'django.db.backends.sqlite3',
    'NAME': BASE_DIR / 'db.sqlite3',
    'OPTIONS': {
        # WAL lets the dashboard read while a form writes, and a busy
        # timeout avoids "database is locked" if two requests overlap.
        'init_command': 'PRAGMA journal_mode=WAL;',
        'timeout': 20,
    },
}

# libpq connection parameters we are willing to carry over from the URL's
# query string. An allowlist, so a stray `?foo=bar` cannot become a connection
# argument that psycopg then rejects.
_LIBPQ_PARAMS = frozenset({
    'sslmode', 'sslrootcert', 'sslcert', 'sslkey', 'channel_binding',
    'connect_timeout', 'application_name', 'options', 'target_session_attrs',
})


def database_from_url(url):
    """Turn a ``postgres://`` URL into a Django DATABASES entry."""
    parts = urlsplit(url)
    if parts.scheme not in ('postgres', 'postgresql'):
        raise ImproperlyConfigured(
            f'DATABASE_URL must start with postgres:// or postgresql://, '
            f'got {parts.scheme or url[:12]!r}.'
        )
    name = unquote(parts.path.lstrip('/'))
    if not parts.hostname or not name:
        raise ImproperlyConfigured(
            'DATABASE_URL needs both a host and a database name, as in '
            'postgresql://user:password@host/dbname'
        )

    options = {
        key: values[0]
        for key, values in parse_qs(parts.query).items()
        if key in _LIBPQ_PARAMS
    }
    # Neon refuses unencrypted connections, so a URL pasted without its query
    # string should still connect rather than fail with something obscure.
    options.setdefault('sslmode', 'require')
    # Serverless invocations are billed by the second; a database that is
    # unreachable should give up quickly rather than hold the request open.
    options.setdefault('connect_timeout', '10')

    host = parts.hostname
    return {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': name,
        'USER': unquote(parts.username or ''),
        'PASSWORD': unquote(parts.password or ''),
        'HOST': host,
        'PORT': str(parts.port or ''),
        'OPTIONS': options,
        # A function frozen between invocations cannot be trusted to still
        # hold a live socket, and Neon counts every connection it is holding.
        # 0 closes with the response; raise it only on a long-lived server.
        'CONN_MAX_AGE': int(os.environ.get('DJANGO_CONN_MAX_AGE') or 0),
        'CONN_HEALTH_CHECKS': True,
        # Neon's pooled endpoint is PgBouncer in transaction mode, which has
        # nowhere to keep a server-side cursor between statements. The CSV
        # export streams with .iterator(), so leaving these on would break it
        # against exactly the endpoint a serverless deploy should be using.
        'DISABLE_SERVER_SIDE_CURSORS': env_bool(
            'DJANGO_DISABLE_SERVER_SIDE_CURSORS',
            default='-pooler.' in host,
        ),
    }


DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
if DATABASE_URL:
    DATABASES = {'default': database_from_url(DATABASE_URL)}
elif ON_VERCEL:
    raise ImproperlyConfigured(
        'DATABASE_URL is required on Vercel: the filesystem is read-only and '
        'not shared between invocations, so SQLite cannot be used there. Set '
        'it to your Neon pooled connection string.'
    )
else:
    DATABASES = {'default': SQLITE_DATABASE}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = os.environ.get('DJANGO_TIME_ZONE', 'Asia/Jakarta')
USE_I18N = True
USE_TZ = True

# Transaction dates are DateFields, so day/week/month buckets never shift with
# the timezone. Localized number formatting is off because amounts go through
# the `rupiah` filter, which owns their presentation.
USE_THOUSAND_SEPARATOR = False

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']

# Hashed, immutable filenames are what you want in production -- but they need
# `collectstatic` to have run, and a Vercel build has no reason to be given the
# production environment just to hash two files. So the manifest is used when
# it is there and skipped when it is not, instead of being a hard requirement
# that turns a missing build step into a 500 on every page.
USE_STATIC_MANIFEST = (
    not (DEBUG or RUNNING_TESTS) and (STATIC_ROOT / 'staticfiles.json').exists()
)

if not USE_STATIC_MANIFEST:
    # Serve straight from static/ through the staticfiles finders, so
    # `collectstatic` is not a prerequisite for running the app anywhere.
    WHITENOISE_USE_FINDERS = True
    # Re-stat on every request only in development, where files change under a
    # running process. In production the tree is fixed for the deployment.
    WHITENOISE_AUTOREFRESH = DEBUG or RUNNING_TESTS

STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': (
            'config.storage.ForgivingManifestStaticFilesStorage'
            if USE_STATIC_MANIFEST
            else 'django.contrib.staticfiles.storage.StaticFilesStorage'
        ),
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'dashboard'
LOGOUT_REDIRECT_URL = 'login'

# Keep me signed in for two weeks so the phone does not ask on every visit.
SESSION_COOKIE_AGE = 60 * 60 * 24 * 14
SESSION_SAVE_EVERY_REQUEST = True

# Uploaded CSVs are parsed in memory; cap the size so a huge file cannot
# exhaust RAM.
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

# The AUD -> IDR rate is fetched from a public API. Off under test, because the
# suite renders every page and would otherwise fire real requests -- slow,
# flaky, and dependent on someone else's uptime. Set DJANGO_FX_FETCH=false to
# run fully offline against the last stored rate.
EXCHANGE_RATE_FETCH_ENABLED = env_bool('DJANGO_FX_FETCH', default=not RUNNING_TESTS)

# Reading a receipt photo through an OpenAI-compatible chat API. The endpoint,
# model and key are all configuration, so the same code runs against DeepSeek,
# a local server, or any other compatible provider without a code change.
#
# Scanning is a *vision* feature, and DeepSeek's public API (api.deepseek.com)
# is text-only: it rejects image content outright. So a key alone is not enough
# to switch the feature on -- AI_VISION is the explicit statement that the
# configured model can actually see. Left off, the Scan button simply is not
# rendered, exactly as it is not rendered without a key, and every other page
# behaves as before.
#
# Forced off under test, like the rate fetch above, so the suite can never fire
# a real request -- an accidental one would be slow, flaky, and billed.
AI_API_KEY = os.environ.get('AI_API_KEY', '').strip()
AI_BASE_URL = os.environ.get('AI_BASE_URL', 'https://api.deepseek.com').strip()
AI_MODEL = os.environ.get('AI_MODEL', 'deepseek-chat').strip()
AI_VISION_ENABLED = env_bool('AI_VISION', default=False)
RECEIPT_SCAN_ENABLED = (
    bool(AI_API_KEY) and AI_VISION_ENABLED and not RUNNING_TESTS
)

# Receipt photos are resized in the browser before upload, so a real one
# arrives at a few hundred KB. This is the backstop against a hand-crafted
# request, and sits under DATA_UPLOAD_MAX_MEMORY_SIZE.
RECEIPT_MAX_UPLOAD_BYTES = 4 * 1024 * 1024

MESSAGE_STORAGE = 'django.contrib.messages.storage.cookie.CookieStorage'

if not DEBUG:
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_BROWSER_XSS_FILTER = True
    SESSION_COOKIE_HTTPONLY = True
    CSRF_COOKIE_HTTPONLY = False
    X_FRAME_OPTIONS = 'DENY'
    # Only enable HTTPS-only cookies when actually serving over TLS,
    # otherwise a plain-HTTP deploy would lock you out of login. Vercel is
    # always TLS and always behind its own proxy, so it defaults to on there.
    if env_bool('DJANGO_HTTPS', default=ON_VERCEL):
        SECURE_SSL_REDIRECT = True
        SESSION_COOKIE_SECURE = True
        CSRF_COOKIE_SECURE = True
        SECURE_HSTS_SECONDS = 31536000
        SECURE_HSTS_INCLUDE_SUBDOMAINS = True
        SECURE_HSTS_PRELOAD = True
        SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
