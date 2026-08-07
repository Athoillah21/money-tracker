"""Aggregation for the dashboard: totals grouped per day, week, and month.

Every function here takes a queryset or plain dates and returns plain data, so
the grouping logic is testable without going through a view.

The one rule that shapes this module: **buckets with no transactions are
returned with a zero total, not omitted.** A chart built from omitted buckets
silently compresses its x-axis, so a fortnight with one quiet week looks like
two busy ones side by side. Zero-filling is what makes the trend honest.
"""

import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q, Sum
from django.db.models.functions import TruncDay, TruncMonth, TruncWeek

from .models import Budget, Category, Kind, Transaction, Transfer, Wallet

ZERO = Decimal('0')

DAY = 'day'
WEEK = 'week'
MONTH = 'month'
PERIODS = (DAY, WEEK, MONTH)

PERIOD_LABELS = {DAY: 'Daily', WEEK: 'Weekly', MONTH: 'Monthly'}

_TRUNC = {DAY: TruncDay, WEEK: TruncWeek, MONTH: TruncMonth}

# Groupings the growth line offers. Day is deliberately absent: a running
# balance is a trend, and a daily one over any useful range is mostly flat
# segments between the few days something actually happened.
GROWTH_PERIODS = (WEEK, MONTH)

# What one bucket is called when naming the date it closes on.
BUCKET_NOUNS = {DAY: 'Day', WEEK: 'Week', MONTH: 'Month'}


# --------------------------------------------------------------- date helpers

def month_start(day):
    return day.replace(day=1)


def month_end(day):
    last = calendar.monthrange(day.year, day.month)[1]
    return day.replace(day=last)


def week_start(day):
    """Monday of the containing week -- matches Django's TruncWeek."""
    return day - timedelta(days=day.weekday())


def add_months(day, count):
    """Shift by whole months, clamping the day so Jan 31 + 1 month is Feb 28."""
    total = day.month - 1 + count
    year = day.year + total // 12
    month = total % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def bucket_start(day, period):
    if period == DAY:
        return day
    if period == WEEK:
        return week_start(day)
    return month_start(day)


def next_bucket(day, period):
    if period == DAY:
        return day + timedelta(days=1)
    if period == WEEK:
        return day + timedelta(days=7)
    return add_months(month_start(day), 1)


def iter_buckets(start, end, period):
    """Every bucket start from `start` to `end`, inclusive of both endpoints."""
    cursor = bucket_start(start, period)
    while cursor <= end:
        yield cursor
        cursor = next_bucket(cursor, period)


def format_bucket(day, period):
    if period == DAY:
        return day.strftime('%d %b')
    if period == WEEK:
        return day.strftime('%d %b')
    return day.strftime('%b %Y')


def format_bucket_long(day, period):
    """Full label for tooltips, where there is room to be unambiguous."""
    if period == DAY:
        return day.strftime('%a, %d %b %Y')
    if period == WEEK:
        return f'Week of {day:%d %b %Y}'
    return day.strftime('%B %Y')


# ------------------------------------------------------------- date ranges

def resolve_range(preset, today=None, start=None, end=None):
    """Turn a preset name into concrete (start, end) dates, inclusive.

    Unknown presets fall back to the current month rather than raising, so a
    stale bookmark or hand-edited query string still renders a usable page.
    """
    today = today or date.today()

    if preset == 'custom' and start and end:
        # Tolerate a backwards range instead of returning an empty page.
        return (start, end) if start <= end else (end, start)
    if preset == 'today':
        return today, today
    if preset == 'last7':
        return today - timedelta(days=6), today
    if preset == 'last30':
        return today - timedelta(days=29), today
    if preset == 'last90':
        return today - timedelta(days=89), today
    if preset == 'last_month':
        previous = add_months(month_start(today), -1)
        return previous, month_end(previous)
    if preset == 'last6months':
        return month_start(add_months(today, -5)), month_end(today)
    if preset == 'year':
        return today.replace(month=1, day=1), today.replace(month=12, day=31)
    if preset == 'all':
        first = Transaction.objects.order_by('date').values_list('date', flat=True).first()
        last = Transaction.objects.order_by('-date').values_list('date', flat=True).first()
        if first is None:
            return month_start(today), month_end(today)
        return first, max(last, today)
    return month_start(today), month_end(today)


RANGE_PRESETS = [
    ('today', 'Today'),
    ('last7', 'Last 7 days'),
    ('last30', 'Last 30 days'),
    ('month', 'This month'),
    ('last_month', 'Last month'),
    ('last90', 'Last 90 days'),
    ('last6months', 'Last 6 months'),
    ('year', 'This year'),
    ('all', 'All time'),
]

# The presets `resolve_range` answers to by name. 'custom' is deliberately not
# one of them: it is the mode you land in by supplying dates, not a name that
# means anything on its own.
PRESET_NAMES = frozenset(name for name, _label in RANGE_PRESETS)


# A daily chart over a year would be 365 unreadable columns, so the dashboard
# suggests a sensible grouping for the span it is showing.
def suggest_period(start, end):
    span = (end - start).days + 1
    if span <= 31:
        return DAY
    if span <= 120:
        return WEEK
    return MONTH


# Past this, a chart is no longer a chart: the columns are sub-pixel, the
# labels all collapse, and on a serverless host the render time is real money.
# "All time" plus an explicit `period=day` is the case this exists for.
MAX_BUCKETS = 400

_COARSER = {DAY: WEEK, WEEK: MONTH, MONTH: MONTH}


def bucket_count(start, end, period):
    """How many buckets `[start, end]` covers, without building them."""
    if end < start:
        start, end = end, start
    if period == DAY:
        return (end - start).days + 1
    if period == WEEK:
        return (end - week_start(start)).days // 7 + 1
    return (end.year - start.year) * 12 + (end.month - start.month) + 1


def clamp_period(period, start, end):
    """Coarsen a grouping that would draw more columns than can be read.

    An explicitly requested period is honoured wherever it is legible; this
    only steps in when the range makes it meaningless, and it steps up one
    level at a time so the result is the finest grouping that still fits.
    """
    if period not in _TRUNC:
        period = MONTH
    while period != MONTH and bucket_count(start, end, period) > MAX_BUCKETS:
        period = _COARSER[period]
    return period


# -------------------------------------------------------------- aggregation

def kpi_totals(qs):
    """Income, expense, and net for a queryset."""
    totals = qs.aggregate(
        income=Sum('amount', filter=Q(category__kind=Kind.INCOME), default=ZERO),
        expense=Sum('amount', filter=Q(category__kind=Kind.EXPENSE), default=ZERO),
    )
    income = totals['income'] or ZERO
    expense = totals['expense'] or ZERO
    return {
        'income': income,
        'expense': expense,
        'net': income - expense,
        'count': qs.count(),
    }


def bucket_totals(qs, period, start, end):
    """Income and expense totals per day / week / month across [start, end].

    Returns a list of dicts ordered oldest to newest, one entry per bucket in
    the range -- including buckets with no transactions, which carry zeros.
    """
    if period not in _TRUNC:
        period = MONTH

    rows = (
        qs.annotate(bucket=_TRUNC[period]('date'))
        .values('bucket', 'category__kind')
        .annotate(total=Sum('amount'))
    )

    # Collapse the two-column result into {bucket: {income, expense}}.
    found = {}
    for row in rows:
        bucket = row['bucket']
        # SQLite returns a date for Trunc on a DateField; other backends may
        # hand back a datetime, so normalise before using it as a key.
        if hasattr(bucket, 'date'):
            bucket = bucket.date()
        entry = found.setdefault(bucket, {'income': ZERO, 'expense': ZERO})
        key = 'income' if row['category__kind'] == Kind.INCOME else 'expense'
        entry[key] += row['total'] or ZERO

    series = []
    for bucket in iter_buckets(start, end, period):
        totals = found.get(bucket, {'income': ZERO, 'expense': ZERO})
        series.append({
            'bucket': bucket,
            'label': format_bucket(bucket, period),
            'label_long': format_bucket_long(bucket, period),
            'income': totals['income'],
            'expense': totals['expense'],
            'net': totals['income'] - totals['expense'],
        })
    return series


def category_totals(qs, kind, limit=None):
    """Per-category totals for one direction, largest first.

    With `limit`, the tail is folded into a single "Other" row rather than
    dropped, so the parts still sum to the reported total.
    """
    rows = (
        qs.filter(category__kind=kind)
        .values('category__id', 'category__name', 'category__color_slot')
        .annotate(total=Sum('amount'))
        .order_by('-total')
    )
    results = [
        {
            'id': row['category__id'],
            'name': row['category__name'],
            'color_slot': row['category__color_slot'],
            'total': row['total'] or ZERO,
        }
        for row in rows
    ]

    if limit is not None and len(results) > limit:
        head, tail = results[:limit], results[limit:]
        head.append({
            'id': None,
            'name': f'Other ({len(tail)})',
            'color_slot': None,
            'total': sum((item['total'] for item in tail), ZERO),
        })
        results = head

    grand_total = sum((item['total'] for item in results), ZERO)
    for item in results:
        item['share'] = (
            float(item['total'] / grand_total * 100) if grand_total else 0.0
        )
    return results


def budget_status(month, today=None):
    """Spent vs limit for every expense category budgeted in `month`.

    `state` is one of good / warning / over, thresholded at 80% and 100%.
    """
    today = today or date.today()
    first = month_start(month)
    last = month_end(month)

    budgets = (
        Budget.objects.filter(month=first)
        .select_related('category')
        .order_by('category__name')
    )
    if not budgets:
        return []

    spent_rows = (
        Transaction.objects.in_range(first, last)
        .filter(category__in=[budget.category_id for budget in budgets])
        .values('category_id')
        .annotate(total=Sum('amount'))
    )
    spent = {row['category_id']: row['total'] or ZERO for row in spent_rows}

    results = []
    for budget in budgets:
        used = spent.get(budget.category_id, ZERO)
        percent = float(used / budget.amount * 100) if budget.amount else 0.0
        if percent >= 100:
            state = 'over'
        elif percent >= 80:
            state = 'warning'
        else:
            state = 'good'
        results.append({
            'budget': budget,
            'category': budget.category,
            'limit': budget.amount,
            'spent': used,
            'remaining': budget.amount - used,
            'over_by': max(used - budget.amount, ZERO),
            'percent': percent,
            # The bar itself stops at 100% so an overspend does not draw
            # outside the track; `percent` keeps the true number for the label.
            'bar_percent': min(percent, 100.0),
            'state': state,
        })
    return results


def _transaction_net_by_wallet(wallet_ids):
    """Income minus expenses, grouped by wallet, in one query."""
    rows = (
        Transaction.objects.filter(wallet_id__in=wallet_ids)
        .values('wallet_id')
        .annotate(
            income=Sum('amount', filter=Q(category__kind=Kind.INCOME), default=ZERO),
            expense=Sum('amount', filter=Q(category__kind=Kind.EXPENSE), default=ZERO),
        )
    )
    return {row['wallet_id']: row['income'] - row['expense'] for row in rows}


def _transfer_net_by_wallet(wallet_ids):
    """Transfers in minus transfers out, per wallet.

    Two queries rather than one: a transfer row names two wallets in two
    different columns, so no single GROUP BY answers both legs at once.
    """
    out = dict(
        Transfer.objects.filter(from_wallet_id__in=wallet_ids)
        .values_list('from_wallet_id').annotate(total=Sum('amount'))
    )
    into = dict(
        Transfer.objects.filter(to_wallet_id__in=wallet_ids)
        .values_list('to_wallet_id').annotate(total=Sum('amount'))
    )
    return {
        pk: into.get(pk, ZERO) - out.get(pk, ZERO) for pk in wallet_ids
    }


def wallet_balances():
    """Current balance per active wallet, plus the combined total.

    A fixed four queries rather than two per wallet: this page always shows
    every wallet, so calling ``Wallet.balance()`` per row would be an N+1 that
    grows with the list. The arithmetic must stay identical to that method --
    ``test_transfers`` pins the two together.
    """
    wallets = list(Wallet.objects.active())
    ids = [wallet.pk for wallet in wallets]
    txn = _transaction_net_by_wallet(ids)
    moved = _transfer_net_by_wallet(ids)
    rows = [
        {
            'wallet': wallet,
            'balance': (
                wallet.opening_balance
                + txn.get(wallet.pk, ZERO)
                + moved.get(wallet.pk, ZERO)
            ),
        }
        for wallet in wallets
    ]
    total = sum((row['balance'] for row in rows), ZERO)
    return rows, total


def wallet_share(rows):
    """Slices for ``charts.donut()``, plus the wallets that have no honest one.

    A ring shows parts of a whole. An overdrawn wallet is not a part of
    anything -- a negative arc runs backwards and overlaps its neighbours --
    and an empty one is an invisible arc with a 0% legend row. Both are pulled
    out and returned separately so the page can name them in words rather than
    dropping them silently.

    ``positive_total`` is therefore *not* the combined balance whenever
    anything is excluded, which is why the caller has to say which figure it is
    showing.

    Takes the rows from ``wallet_balances()`` so the balances are not
    recomputed.
    """
    slices, excluded = [], []
    for row in rows:
        if row['balance'] > ZERO:
            slices.append(row)
        else:
            excluded.append({
                'wallet': row['wallet'],
                'balance': row['balance'],
                'reason': 'negative' if row['balance'] < ZERO else 'zero',
            })

    slices.sort(key=lambda row: row['balance'], reverse=True)
    positive_total = sum((row['balance'] for row in slices), ZERO)

    return (
        [
            {
                'name': row['wallet'].name,
                'total': row['balance'],
                'color_slot': row['wallet'].color_slot,
                'share': (
                    float(row['balance'] / positive_total * 100)
                    if positive_total else 0.0
                ),
            }
            for row in slices
        ],
        excluded,
        positive_total,
    )


def balance_series(period, start, end, today=None):
    """Combined balance across active wallets at the end of each bucket.

    The range is cut off at today. Presets like "this month" and "this year"
    run to the end of the period, and a balance carried forward into those
    weeks would draw full-height columns for time that has not happened --
    stating as fact what is only "nothing has changed it yet". An income chart
    gets away with this because a future bucket is honestly zero; a balance
    chart does not.

    Running, not per-bucket: each point is the balance you would actually have
    seen on that date. So the window cannot start from zero -- the baseline
    carries every wallet's opening balance plus the net of every transaction
    strictly *before* the range. ``bucket_totals`` only knows about the range
    it is handed, so everything earlier is summed here.

    ``bucket_totals`` aligns the first bucket to its containing week or month,
    which can begin before ``start``. That is not double counting: the baseline
    covers everything before ``start`` and the bucket covers the rest, so the
    running total at each bucket's end is still every transaction up to that
    date.

    Transfers are absent on purpose, and that is not an oversight: a transfer
    takes ``amount`` out of one wallet and puts the same ``amount`` into
    another, so its effect on the *combined* total is exactly zero. Including
    them would add and subtract the same number at every point.

    Archived wallets are left out, matching ``wallet_balances()``, so the last
    point equals the total shown beside the chart -- provided the range reaches
    today.
    """
    end = min(end, today or date.today())
    if end < start:
        # A window entirely in the future has nothing to say yet.
        return []

    active = Wallet.objects.active()
    opening = active.aggregate(total=Sum('opening_balance', default=ZERO))['total']

    earlier = (
        Transaction.objects.filter(wallet__is_archived=False, date__lt=start)
        .aggregate(
            income=Sum('amount', filter=Q(category__kind=Kind.INCOME), default=ZERO),
            expense=Sum('amount', filter=Q(category__kind=Kind.EXPENSE), default=ZERO),
        )
    )
    running = opening + earlier['income'] - earlier['expense']

    qs = Transaction.objects.filter(wallet__is_archived=False).in_range(start, end)
    noun = BUCKET_NOUNS.get(period, 'Period')
    series = []
    for row in bucket_totals(qs, period, start, end):
        previous = running
        running += row['net']
        closes = next_bucket(row['bucket'], period) - timedelta(days=1)
        # The final bucket is usually still running, so "ending" would name a
        # date that has not happened yet.
        partial = closes > end
        series.append({
            'bucket': row['bucket'],
            'label': row['label'],
            'label_long': (
                f'As of {end:%d %b %Y}' if partial
                else f'{noun} ending {closes:%d %b %Y}'
            ),
            'balance': running,
            'previous': previous,
            'change': row['net'],
            # Direction is carried as a word, not inferred from the sign by
            # each consumer, so the chart, the tooltip and the screen-reader
            # label cannot disagree about which way a point went.
            'direction': (
                'up' if row['net'] > ZERO
                else 'down' if row['net'] < ZERO
                else 'flat'
            ),
        })
    return series


def dashboard_context(qs, period, start, end, today=None):
    """Everything the dashboard needs, in one place.

    Kept separate from the view so the numbers can be asserted directly in
    tests without rendering a template.
    """
    today = today or date.today()
    return {
        'kpis': kpi_totals(qs),
        'series': bucket_totals(qs, period, start, end),
        'expense_breakdown': category_totals(qs, Kind.EXPENSE, limit=7),
        'income_breakdown': category_totals(qs, Kind.INCOME, limit=7),
        'budgets': budget_status(today, today=today),
    }


def active_categories_exist():
    return Category.objects.active().exists()
