"""Convert every stored amount from rupiah to Australian dollars.

The app used to store rupiah. AUD is now the base currency, so the existing
rows have to be restated once -- otherwise a Rp 8.500.000 salary would render
as A$8,500,000.

The rate is **pinned here, not fetched**. A migration has to produce the same
result on every machine and every replay, including one with no network, so
calling the API from inside it would be wrong twice over. Override with
DJANGO_FX_MIGRATION_RATE if you would rather use the rate on the day you run it.

Reversible: the backward pass multiplies the same constant back. Rounding to
cents is lossy, so a round trip lands within half a rupiah of where it started
-- fine for undoing a mistake, not a substitute for a backup.
"""

import os
from decimal import Decimal, ROUND_HALF_UP

from django.db import migrations
from django.utils import timezone

# Mid-2026 AUD -> IDR, near enough for a one-time restatement.
DEFAULT_RATE = Decimal('12621')

CENTS = Decimal('0.01')
# Amounts are constrained positive (txn_amount_positive) and validated at
# 0.01 minimum, so a tiny rupiah amount has to land on a cent rather than zero.
MIN_AMOUNT = Decimal('0.01')

CONVERTED = [
    # (model, field, floor_at_min)
    ('Transaction', 'amount', True),
    ('Budget', 'amount', True),
    # An opening balance is allowed to be zero or negative, so it is not
    # floored -- only rounded.
    ('Wallet', 'opening_balance', False),
]


def _rate():
    raw = os.environ.get('DJANGO_FX_MIGRATION_RATE')
    return Decimal(raw) if raw else DEFAULT_RATE


def _restate(apps, convert):
    for model_name, field, must_stay_positive in CONVERTED:
        model = apps.get_model('tracker', model_name)
        rows = []
        for row in model.objects.all().iterator():
            value = convert(getattr(row, field))
            if must_stay_positive and value < MIN_AMOUNT:
                value = MIN_AMOUNT
            setattr(row, field, value)
            rows.append(row)
        if rows:
            model.objects.bulk_update(rows, [field], batch_size=200)


def to_aud(apps, schema_editor):
    rate = _rate()
    _restate(apps, lambda v: (v / rate).quantize(CENTS, rounding=ROUND_HALF_UP))

    # Seed the rate row so the app has a usable number before its first fetch,
    # and so the figures on screen agree with the conversion just applied.
    ExchangeRate = apps.get_model('tracker', 'ExchangeRate')
    ExchangeRate.objects.update_or_create(
        base='AUD', quote='IDR',
        defaults={
            'rate': rate,
            'source': 'migration',
            'fetched_at': timezone.now(),
            'last_attempt_at': None,
            'last_error': '',
        },
    )


def to_idr(apps, schema_editor):
    rate = _rate()
    _restate(apps, lambda v: (v * rate).quantize(CENTS, rounding=ROUND_HALF_UP))

    ExchangeRate = apps.get_model('tracker', 'ExchangeRate')
    ExchangeRate.objects.filter(base='AUD', quote='IDR').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('tracker', '0002_exchangerate'),
    ]

    operations = [
        migrations.RunPython(to_aud, to_idr),
    ]
