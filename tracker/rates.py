"""The AUD -> IDR rate: fetching it, caching it, converting with it.

This is the only network call in the app, and everything else here follows from
that. The README promises the tracker works offline, so the rule is: **a page
render never depends on the network succeeding.** A failed fetch keeps the last
known rate and records why it failed; it never raises into a view.

Layers, outermost first:

    to_idr()      convert one amount -- what templates call, once per figure
    current()     the rate object, memoised in-process for a minute
    refresh()     write a fresh rate to the database, swallowing failures
    fetch_remote()  the actual HTTP call, which *does* raise

The 60-second memo matters more than it looks: a dashboard renders dozens of
converted figures, and without it each one would be a database query.

Providers are both key-free and CORS-irrelevant (we call them server-side):

  * open.er-api.com -- six decimal places, updates daily including weekends
  * frankfurter.dev -- European Central Bank reference rates, weekdays only

The second is a fallback, not a peer; ECB publishes once per working day, so it
can be a weekend behind.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.conf import settings
from django.db import DatabaseError
from django.utils import timezone

from .models import BASE_CURRENCY, QUOTE_CURRENCY, ExchangeRate

PRIMARY_URL = 'https://open.er-api.com/v6/latest/AUD'
FALLBACK_URL = 'https://api.frankfurter.dev/v1/latest?from=AUD&to=IDR'

# Short on purpose. This can run inside a page request, so a slow provider must
# cost the reader a moment, not a timeout's worth of blank screen.
TIMEOUT_SECONDS = 4

# Used only when the database has no rate at all -- a fresh clone with no
# network. Roughly the mid-2026 rate; wrong by a few percent beats no app.
FALLBACK_RATE = Decimal('12621')

# How long `current()` reuses its answer without going back to the database.
MEMO_SECONDS = 60

# Anything outside this is a provider bug or a parsing mistake, not a market
# move. Writing it would silently corrupt every figure on the page.
MIN_PLAUSIBLE_RATE = Decimal('1000')
MAX_PLAUSIBLE_RATE = Decimal('100000')

USER_AGENT = 'money-tracker/1.0 (personal finance app)'

_memo = None          # (ExchangeRate, expires_at monotonic)


class RateFetchError(Exception):
    """Every provider failed. Callers keep using the stored rate."""


def _fetching_enabled():
    return getattr(settings, 'EXCHANGE_RATE_FETCH_ENABLED', False)


def _get_json(url):
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode('utf-8'))


def _validated(value):
    """Convert a provider's number to a Decimal we are willing to store.

    Via ``str`` rather than straight from the float, so the decimal expansion
    is the one the provider printed and not a binary approximation of it.
    """
    try:
        rate = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise RateFetchError(f'Unreadable rate: {value!r}') from None
    if not (MIN_PLAUSIBLE_RATE <= rate <= MAX_PLAUSIBLE_RATE):
        raise RateFetchError(f'Implausible rate: {rate}')
    return rate


def _from_primary():
    payload = _get_json(PRIMARY_URL)
    if payload.get('result') == 'error':
        raise RateFetchError(payload.get('error-type', 'provider error'))
    return _validated(payload['rates'][QUOTE_CURRENCY])


def _from_fallback():
    payload = _get_json(FALLBACK_URL)
    return _validated(payload['rates'][QUOTE_CURRENCY])


def fetch_remote():
    """Return ``(rate, source_host)``. Raises RateFetchError if all fail.

    The only function here that raises -- everything above it is expected to
    keep working when the network does not.
    """
    problems = []
    for url, reader in ((PRIMARY_URL, _from_primary), (FALLBACK_URL, _from_fallback)):
        host = urllib.parse.urlsplit(url).netloc
        try:
            return reader(), host
        except RateFetchError as error:
            problems.append(f'{host}: {error}')
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            problems.append(f'{host}: {error}')
        except (KeyError, ValueError, TypeError) as error:
            # A provider changing its response shape lands here.
            problems.append(f'{host}: unexpected response ({error})')
    raise RateFetchError('; '.join(problems) or 'no providers configured')


def _blank_default():
    """The rate object used before anything has ever been fetched."""
    return ExchangeRate(
        base=BASE_CURRENCY, quote=QUOTE_CURRENCY,
        rate=FALLBACK_RATE, source='built-in default',
        fetched_at=timezone.now(),
    )


def stored():
    """The saved rate, or an unsaved built-in default if there is none."""
    row = ExchangeRate.objects.filter(
        base=BASE_CURRENCY, quote=QUOTE_CURRENCY,
    ).first()
    return row or _blank_default()


def refresh(force=False):
    """Fetch and store a new rate. Returns the resulting ExchangeRate.

    Never raises. On failure the previous rate stays exactly as it was and the
    error is recorded on the row, so the settings strip can show what went
    wrong instead of the app pretending everything is fine.
    """
    row = stored()
    if row.is_manual and not force:
        # A manual rate is a deliberate override; a background refresh must not
        # quietly undo it. Only an explicit force (the "back to automatic"
        # button, or the management command with --force) clears it.
        return row

    now = timezone.now()
    try:
        rate, source = fetch_remote()
    except RateFetchError as error:
        row.last_attempt_at = now
        row.last_error = str(error)[:200]
        if row.pk:
            row.save(update_fields=['last_attempt_at', 'last_error'])
        _forget()
        return row

    row, _created = ExchangeRate.objects.update_or_create(
        base=BASE_CURRENCY, quote=QUOTE_CURRENCY,
        defaults={
            'rate': rate,
            'source': source,
            'fetched_at': now,
            'last_attempt_at': now,
            'last_error': '',
        },
    )
    _forget()
    return row


def set_manual(rate):
    """Pin the rate to a typed value until it is switched back to automatic."""
    now = timezone.now()
    row, _created = ExchangeRate.objects.update_or_create(
        base=BASE_CURRENCY, quote=QUOTE_CURRENCY,
        defaults={
            'rate': Decimal(rate),
            'source': 'manual',
            'fetched_at': now,
            'last_attempt_at': None,
            'last_error': '',
        },
    )
    _forget()
    return row


def _forget():
    global _memo
    _memo = None


def current():
    """The rate to use right now. Cheap to call repeatedly, and never raises.

    Refreshes lazily when the stored rate is past ``RATE_MAX_AGE``, which means
    roughly one page view per twelve hours pays for a network round trip. That
    is a deliberate trade: it keeps the app a single process with no scheduler,
    and `manage.py fetch_rate` exists for anyone who would rather it never
    happen during a request.
    """
    global _memo

    now = time.monotonic()
    if _memo is not None and _memo[1] > now:
        return _memo[0]

    try:
        row = stored()
        if _fetching_enabled() and (not row.pk or row.needs_refresh):
            row = refresh()
    except DatabaseError:
        # Migrations not yet applied, or the database is momentarily locked.
        # A missing rate must not be the thing that takes the page down.
        return _blank_default()

    _memo = (row, time.monotonic() + MEMO_SECONDS)
    return row


def rate_value():
    return current().rate


def to_idr(amount):
    """Convert an AUD amount to rupiah. ``None`` in, ``None`` out.

    Rounded to whole rupiah: sub-rupiah amounts are not real money, and a
    converted figure carrying two decimal places would claim a precision the
    rate itself does not have.

    Stays in Decimal end to end -- a float here would put rounding error into
    every figure the dashboard shows.
    """
    if amount is None:
        return None
    if not isinstance(amount, Decimal):
        try:
            amount = Decimal(str(amount))
        except (InvalidOperation, TypeError, ValueError):
            return None
    return (amount * rate_value()).quantize(Decimal('1'), rounding=ROUND_HALF_UP)


def from_idr(amount):
    """Convert a rupiah amount to AUD. ``None`` in, ``None`` out.

    The inverse of ``to_idr``, and the only place a rupiah figure becomes a
    storable one: a receipt printed in rupiah has to be restated before it can
    join a ledger kept in dollars.

    Rounded to cents rather than whole units, because that is the precision
    ``Transaction.amount`` actually holds. Decimal throughout for the same
    reason as above -- this feeds straight into a stored amount.
    """
    if amount is None:
        return None
    if not isinstance(amount, Decimal):
        try:
            amount = Decimal(str(amount))
        except (InvalidOperation, TypeError, ValueError):
            return None
    rate = rate_value()
    if not rate:
        return None
    return (amount / rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
