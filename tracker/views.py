"""Views for the income & expense tracker.

Authentication is enforced globally by LoginRequiredMiddleware (see settings),
so nothing here needs a decorator -- and a view added later cannot ship
unauthenticated by accident.
"""

import csv
import io
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction as db_transaction
from django.db.models import ProtectedError, Q, Sum
from django.db.models.functions import Lower
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from . import analytics, charts, rates, receipts
from .analytics import DAY, MONTH, PERIODS, WEEK
from .forms import (
    MAX_AMOUNT, BudgetForm, CategoryForm, CsvImportForm, RateOverrideForm,
    TransactionForm, TransferForm, WalletForm,
)
from .models import (
    Budget, Category, Kind, Transaction, Transfer, Wallet, WalletType,
)
from .money import format_aud, format_rupiah, parse_aud

PAGE_SIZE = 25


def _parse_date(raw):
    if not raw:
        return None
    try:
        return datetime.strptime(raw.strip(), '%Y-%m-%d').date()
    except (ValueError, AttributeError):
        return None


def _range_from_request(request):
    """Read the range/period filters out of the query string.

    Invalid input is ignored rather than raising, so a hand-edited or stale URL
    still renders a usable page.
    """
    today = timezone.localdate()
    preset = (request.GET.get('range') or '').strip()
    custom_start = _parse_date(request.GET.get('start'))
    custom_end = _parse_date(request.GET.get('end'))

    if preset in analytics.PRESET_NAMES:
        # A named preset owns the range, whatever start/end arrived with it.
        # The filter form always submits its date boxes, so reading them here
        # would let the dates left over from the previous range overrule the
        # preset just chosen -- the dropdown would look stuck.
        custom_start = custom_end = None
    elif custom_start or custom_end:
        preset = 'custom'
        # One-sided custom ranges are common (“everything since March”), so
        # fill the missing end from the data rather than rejecting the input.
        custom_start = custom_start or (
            Transaction.objects.order_by('date')
            .values_list('date', flat=True).first() or today
        )
        custom_end = custom_end or today
    else:
        # Missing or unrecognised, with no dates to fall back on.
        preset = 'month'

    start, end = analytics.resolve_range(
        preset, today=today, start=custom_start, end=custom_end,
    )

    period = request.GET.get('period')
    if period not in PERIODS:
        period = analytics.suggest_period(start, end)
    # An explicit `period=day` over a multi-year range would ask for thousands
    # of columns, so a grouping that cannot be drawn is stepped down instead.
    period = analytics.clamp_period(period, start, end)

    return {
        'start': start,
        'end': end,
        'period': period,
        'preset': preset,
        'today': today,
    }


def _range_context(window):
    return {
        'range_start': window['start'],
        'range_end': window['end'],
        'period': window['period'],
        'period_label': analytics.PERIOD_LABELS[window['period']],
        'preset': window['preset'],
        'range_presets': analytics.RANGE_PRESETS,
        'periods': [(DAY, 'Day'), (WEEK, 'Week'), (MONTH, 'Month')],
        'today': window['today'],
    }


# ------------------------------------------------------------------ dashboard

def dashboard(request):
    window = _range_from_request(request)
    qs = Transaction.objects.in_range(window['start'], window['end'])

    data = analytics.dashboard_context(
        qs, window['period'], window['start'], window['end'],
        today=window['today'],
    )
    wallets, wallet_total = analytics.wallet_balances()

    context = {
        'nav': 'dashboard',
        **_range_context(window),
        **data,
        'trend_chart': charts.trend_chart(data['series'], window['period']),
        'expense_chart': charts.donut(data['expense_breakdown']),
        'income_chart': charts.donut(data['income_breakdown']),
        'wallets': wallets,
        'wallet_total': wallet_total,
        'recent': qs.for_display()[:8],
        'has_data': Transaction.objects.exists(),
        'needs_setup': not (
            Category.objects.active().exists() and Wallet.objects.active().exists()
        ),
    }
    return render(request, 'tracker/dashboard.html', context)


# --------------------------------------------------------------- transactions

def transaction_list(request):
    window = _range_from_request(request)
    qs = Transaction.objects.in_range(window['start'], window['end']).for_display()

    kind = request.GET.get('kind')
    if kind in (Kind.INCOME, Kind.EXPENSE):
        qs = qs.filter(category__kind=kind)

    category_id = request.GET.get('category')
    if category_id and category_id.isdigit():
        qs = qs.filter(category_id=int(category_id))

    wallet_id = request.GET.get('wallet')
    if wallet_id and wallet_id.isdigit():
        qs = qs.filter(wallet_id=int(wallet_id))

    search = (request.GET.get('q') or '').strip()
    if search:
        qs = qs.filter(Q(note__icontains=search) | Q(category__name__icontains=search))

    # Totals are computed over the whole filtered set, not the current page --
    # a per-page total would be a meaningless number.
    totals = analytics.kpi_totals(qs)

    paginator = Paginator(qs, PAGE_SIZE)
    page = paginator.get_page(request.GET.get('page'))

    context = {
        'nav': 'transactions',
        **_range_context(window),
        'page_obj': page,
        'totals': totals,
        'kind': kind or '',
        'selected_category': category_id or '',
        'selected_wallet': wallet_id or '',
        'search': search,
        'categories': Category.objects.all().order_by('kind', Lower('name')),
        'wallets': Wallet.objects.all().order_by(Lower('name')),
        'kinds': Kind.choices,
        'export_query': request.GET.urlencode(),
        'scan_enabled': settings.RECEIPT_SCAN_ENABLED,
    }
    return render(request, 'tracker/transaction_list.html', context)


def _transaction_form_view(request, instance=None):
    if request.method == 'POST':
        form = TransactionForm(request.POST, instance=instance)
        if form.is_valid():
            saved = form.save()
            verb = 'Updated' if instance else 'Added'
            messages.success(
                request,
                f'{verb} {saved.category.get_kind_display().lower()} of '
                f'{format_aud(saved.amount)} — {saved.category.name}.',
            )
            if not instance and 'save_and_add' in request.POST:
                # Logging a batch of receipts is the common case, so offer a
                # path that keeps the form open on the same date.
                return redirect(f"{request.path}?date={saved.date:%Y-%m-%d}")
            return redirect('transaction_list')
    else:
        initial = {}
        prefill_date = _parse_date(request.GET.get('date'))
        if prefill_date:
            initial['date'] = prefill_date
        kind = request.GET.get('kind')
        if kind in (Kind.INCOME, Kind.EXPENSE):
            first = Category.objects.active().filter(kind=kind).first()
            if first:
                initial['category'] = first
        form = TransactionForm(instance=instance, initial=initial)

    return render(request, 'tracker/transaction_form.html', {
        'nav': 'transactions',
        'form': form,
        'instance': instance,
        'title': 'Edit transaction' if instance else 'New transaction',
        'needs_setup': not (
            Category.objects.active().exists() and Wallet.objects.active().exists()
        ),
        # Only offered on new entries: scanning fills a blank form, and on an
        # edit it would be a way to quietly overwrite a recorded amount.
        'scan_enabled': settings.RECEIPT_SCAN_ENABLED and instance is None,
    })


def transaction_create(request):
    return _transaction_form_view(request)


def transaction_edit(request, pk):
    return _transaction_form_view(
        request, instance=get_object_or_404(Transaction, pk=pk),
    )


def transaction_delete(request, pk):
    txn = get_object_or_404(Transaction.objects.for_display(), pk=pk)
    if request.method == 'POST':
        txn.delete()
        messages.success(request, 'Transaction deleted.')
        return redirect('transaction_list')
    return render(request, 'tracker/confirm_delete.html', {
        'nav': 'transactions',
        'object_label': f'{txn.category.name} — {format_aud(txn.amount)}',
        'detail': f'{txn.date:%d %b %Y} · {txn.wallet.name}',
        'cancel_url': 'transaction_list',
        'title': 'Delete transaction',
    })


# ----------------------------------------------------------- receipt scanning

# What the API itself accepts. The browser always sends JPEG, because that is
# what the client-side resize produces; the rest are here so a hand-picked file
# from the gallery still works.
SCAN_MEDIA_TYPES = ('image/jpeg', 'image/png', 'image/gif', 'image/webp')


def _scan_error(message, status=400):
    return JsonResponse({'ok': False, 'error': message}, status=status)


def _scanned_amount(reading):
    """Turn a reading's total and currency into a storable AUD Decimal.

    Returns ``(amount, original_text, error)``. ``original_text`` is set only
    when a conversion happened, so the page can show the rupiah figure the
    receipt actually printed beside the dollars being stored -- a conversion
    the reader cannot see is a conversion they cannot check.
    """
    raw = (reading.total or '').strip()
    if not raw:
        return None, '', 'Could not find a total on that receipt. Enter it by hand.'

    try:
        printed = Decimal(raw)
    except InvalidOperation:
        return None, '', 'Could not read the total as a number. Enter it by hand.'

    if printed <= 0:
        return None, '', 'That total did not read as a positive amount.'

    if reading.currency == 'AUD':
        amount, original = printed.quantize(Decimal('0.01')), ''
    elif reading.currency == 'IDR':
        amount = rates.from_idr(printed)
        if amount is None:
            return None, '', 'No exchange rate available to convert that receipt.'
        original = format_rupiah(printed)
    else:
        # Refusing beats guessing: read as dollars, a Rp 150.000 receipt would
        # become an A$150,000 transaction, and nothing on screen would say so.
        return None, '', (
            'That receipt is not in dollars or rupiah, so the amount cannot be '
            'converted. Enter it by hand.'
        )

    if amount < Decimal('0.01') or amount >= MAX_AMOUNT:
        return None, '', 'That total is outside the range this app can store.'

    return amount, original, ''


@require_POST
def receipt_scan(request):
    """Read an uploaded receipt photo and return the fields as JSON.

    Deliberately does not save anything. The reply is used to fill the ordinary
    transaction form, so every scanned entry still goes through TransactionForm
    and the same POST path as a typed one -- there stays exactly one way for
    money to reach the database.

    The photo is held in memory for the length of this request and then
    dropped. Nothing is written to disk: a receipt is a record of where someone
    was, and the deployment target has a read-only filesystem anyway.
    """
    if not settings.RECEIPT_SCAN_ENABLED:
        # Distinguish the two reasons. The button is not rendered in either
        # case, so only a hand-crafted POST arrives here -- and "you have a key
        # but your model cannot see" is the one worth saying out loud.
        if settings.AI_API_KEY and not settings.AI_VISION_ENABLED:
            return _scan_error(
                'The configured model cannot read images, so scanning is off.',
                status=503,
            )
        return _scan_error('Receipt scanning is not switched on.', status=503)

    upload = request.FILES.get('image')
    if upload is None:
        return _scan_error('No photo was uploaded.')
    if upload.size == 0:
        return _scan_error('That photo is empty.')
    if upload.size > settings.RECEIPT_MAX_UPLOAD_BYTES:
        return _scan_error('That photo is too large. Try again from the camera.')

    media_type = (upload.content_type or '').split(';')[0].strip().lower()
    if media_type not in SCAN_MEDIA_TYPES:
        return _scan_error('That file is not an image the reader can accept.')

    result = receipts.read_receipt(upload.read(), media_type=media_type)
    if not result.ok:
        # An upstream problem, not something the caller sent wrong.
        return _scan_error(result.error, status=502)

    reading = result.reading
    amount, original, error = _scanned_amount(reading)
    if error:
        return _scan_error(error, status=422)

    # An unrecognised name means the model picked something not on the list, so
    # leave the field blank rather than guess at what it meant.
    category = None
    if reading.category:
        category = (
            Category.objects.active().expenses()
            .filter(name__iexact=reading.category.strip()).first()
        )

    scanned_date = _parse_date(reading.date)
    if scanned_date and scanned_date > timezone.localdate():
        # A future date is a misread year far more often than a real one, and
        # today is the safer default for something bought today.
        scanned_date = None

    return JsonResponse({
        'ok': True,
        'amount': format_aud(amount, with_symbol=False),
        'amount_text': format_aud(amount),
        'date': scanned_date.isoformat() if scanned_date else '',
        'category_id': category.pk if category else None,
        'note': (reading.note or '').strip()[:200],
        'merchant': (reading.merchant or '').strip()[:120],
        'confident': reading.confidence == 'high',
        'original': original,
    })


# ----------------------------------------------------------------- categories

def category_list(request):
    categories = Category.objects.annotate(
        used=Sum('transactions__amount'),
    ).order_by('kind', Lower('name'))
    return render(request, 'tracker/category_list.html', {
        'nav': 'categories',
        'income_categories': [c for c in categories if c.kind == Kind.INCOME],
        'expense_categories': [c for c in categories if c.kind == Kind.EXPENSE],
    })


def _category_form_view(request, instance=None):
    if request.method == 'POST':
        form = CategoryForm(request.POST, instance=instance)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request,
                f'{"Updated" if instance else "Created"} category '
                f'"{saved.name}".',
            )
            return redirect('category_list')
    else:
        initial = {}
        kind = request.GET.get('kind')
        if kind in (Kind.INCOME, Kind.EXPENSE):
            initial['kind'] = kind
        form = CategoryForm(instance=instance, initial=initial)

    return render(request, 'tracker/category_form.html', {
        'nav': 'categories',
        'form': form,
        'instance': instance,
        'title': 'Edit category' if instance else 'New category',
    })


def category_create(request):
    return _category_form_view(request)


def category_edit(request, pk):
    return _category_form_view(
        request, instance=get_object_or_404(Category, pk=pk),
    )


def category_delete(request, pk):
    """Delete if unused; otherwise offer archiving.

    Hard-deleting a category with history would either orphan or cascade away
    real transactions, so the FK is PROTECTed and this view routes the user to
    archiving instead -- which hides it from new entries while leaving the
    history intact.
    """
    category = get_object_or_404(Category, pk=pk)
    in_use_count = category.transactions.count()

    if request.method == 'POST':
        if request.POST.get('action') == 'archive':
            category.is_archived = True
            category.save(update_fields=['is_archived'])
            messages.success(
                request,
                f'Archived "{category.name}". Its {in_use_count} '
                f'transaction{"s" if in_use_count != 1 else ""} are unchanged.',
            )
            return redirect('category_list')
        try:
            category.delete()
        except ProtectedError:
            messages.error(
                request,
                f'"{category.name}" still has transactions, so it cannot be '
                f'deleted. Archive it instead.',
            )
            return redirect('category_list')
        messages.success(request, f'Deleted category "{category.name}".')
        return redirect('category_list')

    return render(request, 'tracker/category_delete.html', {
        'nav': 'categories',
        'category': category,
        'in_use_count': in_use_count,
        'total': category.transactions.aggregate(
            total=Sum('amount', default=Decimal('0')),
        )['total'],
    })


# -------------------------------------------------------------------- wallets

def _growth_window(request):
    """Range and grouping for the wallet growth chart.

    Reuses the dashboard's filter reader -- same presets, same custom dates,
    same defaulting to this month -- then narrows the grouping to week or
    month. A running balance grouped by day is mostly flat segments between the
    few days something actually happened, so the control does not offer it.
    """
    window = _range_from_request(request)
    period = request.GET.get('period')
    if period not in analytics.GROWTH_PERIODS:
        period = WEEK
    # clamp_period only ever coarsens, so the result stays inside
    # GROWTH_PERIODS.
    window['period'] = analytics.clamp_period(
        period, window['start'], window['end'],
    )
    return window


def wallet_list(request):
    rows, total = analytics.wallet_balances()
    archived = Wallet.objects.filter(is_archived=True).order_by(Lower('name'))
    slices, share_excluded, positive_total = analytics.wallet_share(rows)

    window = _growth_window(request)
    series = analytics.balance_series(
        window['period'], window['start'], window['end'], today=window['today'],
    )

    context = {
        'nav': 'wallets',
        'rows': rows,
        'total': total,
        'archived': archived,
        'share_chart': charts.donut(slices),
        'share_excluded': share_excluded,
        # Equal to `total` only when nothing was excluded, which is exactly why
        # the template has to label which of the two it is showing.
        'positive_total': positive_total,
        'balance_chart': charts.balance_chart(series),
        # The rows behind the chart, so a test can assert what was plotted
        # rather than re-deriving it from SVG geometry.
        'balance_chart_series': series,
        'transfers': Transfer.objects.for_display()[:10],
        'transfer_count': Transfer.objects.count(),
    }
    context.update(_range_context(window))
    # What the chart actually drew. `balance_series` stops at today, so a
    # preset running to the end of the month would otherwise be captioned with
    # a range wider than the columns on screen.
    context['plotted_end'] = min(window['end'], window['today'])
    # The shared filter partial lists whatever `periods` holds; day is not on
    # offer here, so it must not appear as a choice.
    context['periods'] = [(WEEK, 'Week'), (MONTH, 'Month')]
    return render(request, 'tracker/wallet_list.html', context)


def _wallet_form_view(request, instance=None):
    if request.method == 'POST':
        form = WalletForm(request.POST, instance=instance)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request,
                f'{"Updated" if instance else "Created"} wallet "{saved.name}".',
            )
            return redirect('wallet_list')
    else:
        form = WalletForm(instance=instance)
    return render(request, 'tracker/wallet_form.html', {
        'nav': 'wallets',
        'form': form,
        'instance': instance,
        'title': 'Edit wallet' if instance else 'New wallet',
    })


def wallet_create(request):
    return _wallet_form_view(request)


def wallet_edit(request, pk):
    return _wallet_form_view(request, instance=get_object_or_404(Wallet, pk=pk))


def wallet_delete(request, pk):
    wallet = get_object_or_404(Wallet, pk=pk)
    in_use_count = wallet.transactions.count()
    # Both transfer legs are PROTECT too, so a wallet whose only history is a
    # transfer is equally undeletable -- and saying "transactions" there would
    # send someone looking for rows that do not exist.
    transfer_count = Transfer.objects.involving(wallet).count()

    if request.method == 'POST':
        if request.POST.get('action') == 'archive':
            wallet.is_archived = True
            wallet.save(update_fields=['is_archived'])
            messages.success(request, f'Archived "{wallet.name}".')
            return redirect('wallet_list')
        try:
            wallet.delete()
        except ProtectedError:
            held = []
            if in_use_count:
                held.append('transactions')
            if transfer_count:
                held.append('transfers')
            messages.error(
                request,
                f'"{wallet.name}" still has {" and ".join(held) or "history"}. '
                f'Archive it instead.',
            )
            return redirect('wallet_list')
        messages.success(request, f'Deleted wallet "{wallet.name}".')
        return redirect('wallet_list')

    return render(request, 'tracker/wallet_delete.html', {
        'nav': 'wallets',
        'wallet': wallet,
        'in_use_count': in_use_count,
        'transfer_count': transfer_count,
        'balance': wallet.balance(),
    })


def _transfer_form_view(request, instance=None):
    if request.method == 'POST':
        form = TransferForm(request.POST, instance=instance)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request,
                f'{"Updated" if instance else "Moved"} '
                f'{format_aud(saved.amount)} from {saved.from_wallet.name} '
                f'to {saved.to_wallet.name}.',
            )
            return redirect('wallet_list')
    else:
        form = TransferForm(instance=instance)
    return render(request, 'tracker/transfer_form.html', {
        'nav': 'wallets',
        'form': form,
        'instance': instance,
        'title': 'Edit transfer' if instance else 'Move money',
        # Two wallets are the minimum for a transfer to mean anything, so say
        # so rather than offering a form that cannot validate.
        'needs_setup': Wallet.objects.active().count() < 2,
    })


def transfer_create(request):
    return _transfer_form_view(request)


def transfer_edit(request, pk):
    return _transfer_form_view(request, instance=get_object_or_404(Transfer, pk=pk))


def transfer_delete(request, pk):
    transfer = get_object_or_404(
        Transfer.objects.for_display(), pk=pk,
    )
    if request.method == 'POST':
        transfer.delete()
        messages.success(request, 'Deleted the transfer.')
        return redirect('wallet_list')

    return render(request, 'tracker/confirm_delete.html', {
        'nav': 'wallets',
        'title': 'Delete transfer',
        'object_label': (
            f'{format_aud(transfer.amount)} from '
            f'{transfer.from_wallet.name} to {transfer.to_wallet.name}'
        ),
        'detail': (
            f'{transfer.date:%d %b %Y}. Both wallet balances go back to what '
            f'they were before this move.'
        ),
        'cancel_url': 'wallet_list',
    })


# -------------------------------------------------------------------- budgets

def budget_list(request):
    raw_month = request.GET.get('month')
    month = None
    if raw_month:
        try:
            month = datetime.strptime(raw_month.strip(), '%Y-%m').date()
        except ValueError:
            month = None
    month = analytics.month_start(month or timezone.localdate())

    if request.method == 'POST':
        form = BudgetForm(request.POST, month=month)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request,
                f'Budget for {saved.category.name} set to '
                f'{format_aud(saved.amount)}.',
            )
            return redirect(f"{request.path}?month={saved.month:%Y-%m}")
    else:
        form = BudgetForm(month=month)

    statuses = analytics.budget_status(month, today=timezone.localdate())
    budgeted = sum((row['limit'] for row in statuses), Decimal('0'))
    spent = sum((row['spent'] for row in statuses), Decimal('0'))

    # Spending that no budget covers -- otherwise the page implies the totals
    # above are all of this month's outgoings.
    unbudgeted = (
        Transaction.objects.in_range(month, analytics.month_end(month))
        .expenses()
        .exclude(category__budgets__month=month)
        .aggregate(total=Sum('amount', default=Decimal('0')))['total']
    )

    return render(request, 'tracker/budget_list.html', {
        'nav': 'budgets',
        'form': form,
        'month': month,
        'prev_month': analytics.add_months(month, -1),
        'next_month': analytics.add_months(month, 1),
        'statuses': statuses,
        'budgeted': budgeted,
        'spent': spent,
        'remaining': budgeted - spent,
        'unbudgeted': unbudgeted,
        'has_expense_categories': Category.objects.active().expenses().exists(),
    })


def budget_delete(request, pk):
    budget = get_object_or_404(Budget.objects.select_related('category'), pk=pk)
    month = budget.month
    if request.method == 'POST':
        budget.delete()
        messages.success(request, f'Removed budget for {budget.category.name}.')
        return redirect(f'{reverse("budget_list")}?month={month:%Y-%m}')
    return render(request, 'tracker/confirm_delete.html', {
        'nav': 'budgets',
        'object_label': f'{budget.category.name} budget',
        'detail': f'{budget.month:%B %Y} · {format_aud(budget.amount)}',
        'cancel_url': 'budget_list',
        'title': 'Remove budget',
    })


# ----------------------------------------------------------------- fx rate

def _back_to(request, fallback='dashboard'):
    """Return to the page the form was submitted from, if it is ours.

    The rate controls sit on the dashboard today but are a partial, so they
    could appear anywhere. Validating the referer means the redirect can follow
    the user without becoming an open redirect.
    """
    referer = request.META.get('HTTP_REFERER')
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        return redirect(referer)
    return redirect(fallback)


@require_POST
def rate_refresh(request):
    """Fetch the rate now, and switch back to automatic if it was pinned."""
    row = rates.refresh(force=True)
    # `refresh(force=True)` always attempts the fetch, so a recorded error is
    # this attempt's error -- including when the stored rate was a manual one.
    # Reporting success there would claim a rate that was never fetched.
    if row.last_error:
        # Local time, and no `%-d`: that flag is a glibc extension and raises
        # on Windows, which would turn a failed fetch into a 500.
        seen = timezone.localtime(row.fetched_at)
        messages.error(
            request,
            f'Could not reach the rate provider, so the rate from '
            f'{seen:%d %b %H:%M} is still in use. ({row.last_error})',
        )
    else:
        messages.success(
            request, f'Rate updated: 1 AUD = {format_rupiah(row.rate)}.',
        )
    return _back_to(request)


@require_POST
def rate_override(request):
    """Pin the rate by hand, for when the fetched one is not the one you got."""
    form = RateOverrideForm(request.POST)
    if form.is_valid():
        row = rates.set_manual(form.cleaned_data['rate'])
        messages.success(
            request,
            f'Rate pinned at 1 AUD = {format_rupiah(row.rate)}. '
            f'Refresh to go back to the live rate.',
        )
    else:
        # A form this small has nowhere to render field errors, so the message
        # strip carries them instead of the page silently doing nothing.
        for error in form.errors.get('rate', ['That rate could not be read.']):
            messages.error(request, error)
    return _back_to(request)


# ------------------------------------------------------------------------ csv

CSV_HEADER = ['date', 'kind', 'category', 'wallet', 'amount', 'note']


class _ImportAborted(Exception):
    """Internal signal to roll back an import that had row errors."""


def export_csv(request):
    """Export the current filter selection, so what you see is what you get."""
    window = _range_from_request(request)
    qs = Transaction.objects.in_range(window['start'], window['end']).for_display()

    kind = request.GET.get('kind')
    if kind in (Kind.INCOME, Kind.EXPENSE):
        qs = qs.filter(category__kind=kind)
    category_id = request.GET.get('category')
    if category_id and category_id.isdigit():
        qs = qs.filter(category_id=int(category_id))
    wallet_id = request.GET.get('wallet')
    if wallet_id and wallet_id.isdigit():
        qs = qs.filter(wallet_id=int(wallet_id))
    search = (request.GET.get('q') or '').strip()
    if search:
        qs = qs.filter(Q(note__icontains=search) | Q(category__name__icontains=search))

    filename = (
        f'transactions-{slugify(str(window["start"]))}'
        f'-to-{slugify(str(window["end"]))}.csv'
    )
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    # A BOM makes Excel open the file as UTF-8 instead of mangling accents.
    response.write('﻿')

    writer = csv.writer(response)
    writer.writerow(CSV_HEADER)
    for txn in qs.iterator(chunk_size=500):
        writer.writerow([
            txn.date.isoformat(),
            txn.category.get_kind_display(),
            txn.category.name,
            txn.wallet.name,
            # Plain machine-readable decimal, not the display format, so the
            # file round-trips through this app and through spreadsheets.
            f'{txn.amount:.2f}',
            txn.note,
        ])
    return response


def _normalise_header(fieldnames):
    return [(name or '').strip().lower().lstrip('﻿') for name in fieldnames]


def _resolve_kind(raw):
    value = (raw or '').strip().lower()
    if value in ('in', 'income', 'masuk', 'pemasukan', 'credit', '+'):
        return Kind.INCOME
    if value in ('ex', 'expense', 'keluar', 'pengeluaran', 'debit', '-'):
        return Kind.EXPENSE
    return None


def import_csv(request):
    """Import transactions from CSV, reporting per-row problems.

    The whole import runs in one transaction: a file that fails halfway leaves
    nothing behind, so you can fix the CSV and retry from a known state
    instead of hunting for which rows made it in.
    """
    result = None
    if request.method == 'POST':
        form = CsvImportForm(request.POST, request.FILES)
        if form.is_valid():
            result = _run_import(
                form.cleaned_data['csv_file'],
                create_missing=form.cleaned_data['create_missing'],
                skip_duplicates=form.cleaned_data['skip_duplicates'],
            )
            if result['created'] and not result['errors']:
                messages.success(
                    request,
                    f'Imported {result["created"]} transaction'
                    f'{"s" if result["created"] != 1 else ""}.',
                )
                return redirect('transaction_list')
    else:
        form = CsvImportForm()

    return render(request, 'tracker/import_csv.html', {
        'nav': 'transactions',
        'form': form,
        'result': result,
        'header': CSV_HEADER,
    })


def _run_import(upload, create_missing=True, skip_duplicates=True):
    errors = []
    created = 0
    skipped = 0
    new_categories = []
    new_wallets = []

    try:
        raw = upload.read().decode('utf-8-sig')
    except UnicodeDecodeError:
        try:
            upload.seek(0)
            # Excel on Windows often saves as cp1252 rather than UTF-8.
            raw = upload.read().decode('cp1252')
        except (UnicodeDecodeError, LookupError):
            return {
                'created': 0, 'skipped': 0,
                'errors': [{'row': '-', 'message': 'Could not read the file as text.'}],
                'new_categories': [], 'new_wallets': [],
            }

    # Sniff the delimiter: exports from Indonesian locale Excel use semicolons.
    sample = raw[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel

    reader = csv.DictReader(io.StringIO(raw), dialect=dialect)
    if not reader.fieldnames:
        return {
            'created': 0, 'skipped': 0,
            'errors': [{'row': '-', 'message': 'The file has no header row.'}],
            'new_categories': [], 'new_wallets': [],
        }

    reader.fieldnames = _normalise_header(reader.fieldnames)
    missing = [c for c in ('date', 'category', 'amount') if c not in reader.fieldnames]
    if missing:
        return {
            'created': 0, 'skipped': 0,
            'errors': [{
                'row': '-',
                'message': (
                    f'Missing required column(s): {", ".join(missing)}. '
                    f'Expected header: {", ".join(CSV_HEADER)}.'
                ),
            }],
            'new_categories': [], 'new_wallets': [],
        }

    default_wallet = Wallet.objects.active().first()
    category_cache = {}
    wallet_cache = {}

    try:
        with db_transaction.atomic():
            for line_no, row in enumerate(reader, start=2):
                if not any((value or '').strip() for value in row.values()):
                    continue  # blank line

                txn_date = _parse_date((row.get('date') or '').strip())
                if txn_date is None:
                    errors.append({
                        'row': line_no,
                        'message': f'Bad date "{row.get("date")}" (use YYYY-MM-DD).',
                    })
                    continue

                try:
                    amount = parse_aud(row.get('amount'))
                except ValueError as exc:
                    errors.append({'row': line_no, 'message': str(exc)})
                    continue
                if amount <= 0:
                    # A negative amount is how many exports mark an expense;
                    # the kind column carries that here, so take the size only.
                    amount = abs(amount)
                if amount == 0:
                    errors.append({'row': line_no, 'message': 'Amount is zero.'})
                    continue

                cat_name = (row.get('category') or '').strip()
                if not cat_name:
                    errors.append({'row': line_no, 'message': 'Category is empty.'})
                    continue

                kind = _resolve_kind(row.get('kind'))
                if kind is None:
                    # Fall back to an existing category of that name before
                    # giving up, so a file without a kind column still works.
                    existing = Category.objects.filter(name__iexact=cat_name).first()
                    if existing:
                        kind = existing.kind
                    else:
                        errors.append({
                            'row': line_no,
                            'message': (
                                f'Cannot tell if "{cat_name}" is income or '
                                f'expense. Add a "kind" column.'
                            ),
                        })
                        continue

                cache_key = (cat_name.lower(), kind)
                category = category_cache.get(cache_key)
                if category is None:
                    category = Category.objects.filter(
                        name__iexact=cat_name, kind=kind,
                    ).first()
                    if category is None:
                        if not create_missing:
                            errors.append({
                                'row': line_no,
                                'message': f'Unknown category "{cat_name}".',
                            })
                            continue
                        # Spread new categories across palette slots so a bulk
                        # import does not make everything the same colour.
                        slot = str((Category.objects.count() % 8) + 1)
                        category = Category.objects.create(
                            name=cat_name, kind=kind, color_slot=slot,
                        )
                        new_categories.append(category.name)
                    category_cache[cache_key] = category

                wallet_name = (row.get('wallet') or '').strip()
                wallet = None
                if wallet_name:
                    wallet = wallet_cache.get(wallet_name.lower())
                    if wallet is None:
                        wallet = Wallet.objects.filter(name__iexact=wallet_name).first()
                        if wallet is None:
                            if not create_missing:
                                errors.append({
                                    'row': line_no,
                                    'message': f'Unknown wallet "{wallet_name}".',
                                })
                                continue
                            wallet = Wallet.objects.create(
                                name=wallet_name, wallet_type=WalletType.OTHER,
                            )
                            new_wallets.append(wallet.name)
                        wallet_cache[wallet_name.lower()] = wallet
                else:
                    wallet = default_wallet
                    if wallet is None:
                        wallet = Wallet.objects.create(
                            name='Cash', wallet_type=WalletType.CASH,
                        )
                        new_wallets.append(wallet.name)
                        default_wallet = wallet

                note = (row.get('note') or '').strip()[:200]

                if skip_duplicates and Transaction.objects.filter(
                    date=txn_date, amount=amount, category=category,
                    wallet=wallet, note=note,
                ).exists():
                    skipped += 1
                    continue

                Transaction.objects.create(
                    date=txn_date, amount=amount, category=category,
                    wallet=wallet, note=note,
                )
                created += 1

            if errors:
                # Nothing is committed unless the whole file is clean.
                raise _ImportAborted
    except _ImportAborted:
        created = 0
        skipped = 0
        new_categories = []
        new_wallets = []

    return {
        'created': created,
        'skipped': skipped,
        'errors': errors,
        'new_categories': new_categories,
        'new_wallets': new_wallets,
    }
