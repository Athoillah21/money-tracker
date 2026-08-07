"""Data model for the income & expense tracker.

Three choices here are deliberate and worth knowing before editing:

1. Money is always ``Decimal``, never ``float`` -- binary floats cannot hold
   0.10 exactly, so repeated sums drift.
2. A transaction does not store whether it is income or expense. That fact
   lives on its category, reached as ``category__kind``. Storing it in both
   places would allow a row to claim "income" while pointing at an expense
   category, with nothing to reconcile the two.
3. ``Transaction.date`` is a ``DateField``, not a ``DateTimeField``. Grouping a
   datetime into days depends on the active timezone, so an 11pm entry can land
   in the wrong day's bucket. A plain date cannot drift.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

# Chart palette slots, validated for colorblind separation. Categories pick a
# slot rather than a freeform hex so a colour choice can never make two
# categories indistinguishable.
COLOR_SLOTS = [
    ('1', 'Blue', '#2a78d6'),
    ('2', 'Orange', '#eb6834'),
    ('3', 'Aqua', '#1baf7a'),
    ('4', 'Yellow', '#eda100'),
    ('5', 'Magenta', '#e87ba4'),
    ('6', 'Green', '#008300'),
    ('7', 'Violet', '#4a3aa7'),
    ('8', 'Red', '#e34948'),
]
COLOR_SLOT_CHOICES = [(slot, name) for slot, name, _hex in COLOR_SLOTS]
COLOR_SLOT_HEX = {slot: hex_value for slot, _name, hex_value in COLOR_SLOTS}
# The same eight hues re-stepped for a dark surface -- not an inverted flip.
DARK_SLOT_HEX = {
    '1': '#3987e5',
    '2': '#d95926',
    '3': '#199e70',
    '4': '#c98500',
    '5': '#d55181',
    '6': '#008300',
    '7': '#9085e9',
    '8': '#e66767',
}

MONEY_FIELD = {
    'max_digits': 14,          # far more Australian dollars than anyone tracks
    'decimal_places': 2,
}

# Base and quote for the one pair this app converts. Amounts are stored in the
# base; the quote is only ever a derived display figure.
BASE_CURRENCY = 'AUD'
QUOTE_CURRENCY = 'IDR'

# Past this age the stored rate is refetched on the next page view.
RATE_MAX_AGE = timedelta(hours=12)
# Past this, the UI says so out loud rather than quietly showing an old number.
RATE_STALE_AFTER = timedelta(hours=36)


class Kind(models.TextChoices):
    INCOME = 'IN', 'Income'
    EXPENSE = 'EX', 'Expense'


class WalletType(models.TextChoices):
    CASH = 'CASH', 'Cash'
    BANK = 'BANK', 'Bank account'
    EWALLET = 'EWAL', 'E-wallet'
    OTHER = 'OTHR', 'Other'


class CategoryQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_archived=False)

    def income(self):
        return self.filter(kind=Kind.INCOME)

    def expenses(self):
        return self.filter(kind=Kind.EXPENSE)


class Category(models.Model):
    """A user-editable label for money in or money out."""

    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=2, choices=Kind.choices)
    color_slot = models.CharField(
        max_length=1, choices=COLOR_SLOT_CHOICES, default='1',
        help_text='Colour used for this category across the app.',
    )
    # Archiving instead of deleting keeps historical transactions readable.
    is_archived = models.BooleanField(
        default=False,
        help_text='Hidden from new entries, but past transactions keep it.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = CategoryQuerySet.as_manager()

    class Meta:
        ordering = ['kind', 'name']
        verbose_name_plural = 'categories'
        constraints = [
            # Case-insensitive, so "Food" and "food" cannot both exist. Scoped
            # to kind, so "Bonus" can be both an income and an expense label.
            models.UniqueConstraint(
                Lower('name'), 'kind',
                name='unique_category_name_per_kind',
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def color(self):
        return COLOR_SLOT_HEX.get(self.color_slot, COLOR_SLOT_HEX['1'])

    @property
    def dark_color(self):
        return DARK_SLOT_HEX.get(self.color_slot, DARK_SLOT_HEX['1'])

    @property
    def is_income(self):
        return self.kind == Kind.INCOME

    @property
    def in_use(self):
        return self.transactions.exists()


class WalletQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_archived=False)


class Wallet(models.Model):
    """Where the money physically sits: cash, a bank account, an e-wallet."""

    name = models.CharField(max_length=60, unique=True)
    wallet_type = models.CharField(
        max_length=4, choices=WalletType.choices, default=WalletType.CASH,
    )
    opening_balance = models.DecimalField(
        **MONEY_FIELD, default=Decimal('0'),
        help_text='Balance before you started tracking here.',
    )
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = WalletQuerySet.as_manager()

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def in_use(self):
        return (
            self.transactions.exists()
            or self.transfers_out.exists()
            or self.transfers_in.exists()
        )

    @property
    def color_slot(self):
        """Chart slot, derived from the pk rather than chosen.

        Stable for the life of the row, and needs no field, migration or
        picker. Cycling by position in the list would not be: wallets are
        ordered by name, so adding or renaming one would recolour every other.

        Past eight wallets two share a hue. The donut's slice gap and its named
        legend row already keep same-coloured neighbours apart, and the legend
        is what carries identity anyway.
        """
        return str(self.pk % 8 + 1) if self.pk else '1'

    def balance(self):
        """Opening balance, plus income minus expenses, plus transfers in
        minus transfers out.

        Computed on demand rather than stored: a cached balance column would
        drift the moment a transaction is edited or deleted outside the normal
        path (admin, shell, CSV import), and nothing would detect the drift.

        For a whole list of wallets use ``analytics.wallet_balances()``, which
        does this arithmetic for every wallet in a fixed number of queries
        rather than two per wallet.
        """
        totals = self.transactions.aggregate(
            income=models.Sum(
                'amount', filter=models.Q(category__kind=Kind.INCOME),
                default=Decimal('0'),
            ),
            expense=models.Sum(
                'amount', filter=models.Q(category__kind=Kind.EXPENSE),
                default=Decimal('0'),
            ),
        )
        moved = Transfer.objects.involving(self).aggregate(
            into=models.Sum(
                'amount', filter=models.Q(to_wallet=self), default=Decimal('0'),
            ),
            out=models.Sum(
                'amount', filter=models.Q(from_wallet=self), default=Decimal('0'),
            ),
        )
        return (
            self.opening_balance
            + totals['income'] - totals['expense']
            + moved['into'] - moved['out']
        )


class TransactionQuerySet(models.QuerySet):
    def income(self):
        return self.filter(category__kind=Kind.INCOME)

    def expenses(self):
        return self.filter(category__kind=Kind.EXPENSE)

    def in_range(self, start, end):
        """Inclusive both ends -- 'this month' must include the 1st and 31st."""
        return self.filter(date__gte=start, date__lte=end)

    def for_display(self):
        # Every list view shows the category and wallet name, so join them once
        # instead of firing two extra queries per row.
        return self.select_related('category', 'wallet')


class Transaction(models.Model):
    """One movement of money, in or out. Direction comes from the category."""

    date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(
        **MONEY_FIELD,
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text='Always positive. Direction comes from the category.',
    )
    category = models.ForeignKey(
        Category, on_delete=models.PROTECT, related_name='transactions',
    )
    wallet = models.ForeignKey(
        Wallet, on_delete=models.PROTECT, related_name='transactions',
    )
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TransactionQuerySet.as_manager()

    class Meta:
        # Newest first; the pk tiebreak keeps pagination stable when several
        # transactions share a date, which is the common case.
        ordering = ['-date', '-pk']
        indexes = [
            # Matches the default ordering, so the paginated list is an index
            # scan rather than a sort of the whole table. Must name the real
            # column: `pk` is an alias and is rejected in an index.
            models.Index(fields=['-date', '-id'], name='txn_date_pk_idx'),
            models.Index(fields=['category'], name='txn_category_idx'),
            models.Index(fields=['wallet'], name='txn_wallet_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0), name='txn_amount_positive',
            ),
        ]

    def __str__(self):
        return f'{self.date} {self.category} {self.amount}'

    @property
    def kind(self):
        return self.category.kind

    @property
    def is_income(self):
        return self.category.kind == Kind.INCOME

    @property
    def signed_amount(self):
        """Positive for income, negative for expense -- for net calculations."""
        return self.amount if self.is_income else -self.amount


class TransferQuerySet(models.QuerySet):
    def in_range(self, start, end):
        """Inclusive both ends, matching TransactionQuerySet."""
        return self.filter(date__gte=start, date__lte=end)

    def for_display(self):
        # Every row names both wallets, so join them once rather than firing
        # two extra queries per row.
        return self.select_related('from_wallet', 'to_wallet')

    def involving(self, wallet):
        return self.filter(
            models.Q(from_wallet=wallet) | models.Q(to_wallet=wallet),
        )


class Transfer(models.Model):
    """Money moved between two wallets. Never income, never expense.

    Deliberately not a pair of Transactions. Direction on a transaction comes
    from its category, and there is no category meaning "neither in nor out" --
    a synthetic one would have to claim ``IN`` or ``EX`` and would then land in
    every KPI, category total, budget and chart in the app, suppressible only
    by an ``exclude()`` that every future query has to remember. Keeping
    transfers in their own table makes "a transfer is not income or expense" a
    fact about the schema instead.

    It also avoids storing one movement as two rows with nothing to reconcile
    them, which is the same reasoning as point 2 in the module docstring.
    """

    date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(
        **MONEY_FIELD,
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text='Always positive. It leaves one wallet and lands in the other.',
    )
    from_wallet = models.ForeignKey(
        Wallet, on_delete=models.PROTECT, related_name='transfers_out',
    )
    to_wallet = models.ForeignKey(
        Wallet, on_delete=models.PROTECT, related_name='transfers_in',
    )
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TransferQuerySet.as_manager()

    class Meta:
        ordering = ['-date', '-pk']
        indexes = [
            models.Index(fields=['-date', '-id'], name='transfer_date_pk_idx'),
            models.Index(fields=['from_wallet'], name='transfer_from_idx'),
            models.Index(fields=['to_wallet'], name='transfer_to_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name='transfer_amount_positive',
            ),
            # A wallet cannot transfer to itself: both legs would cancel, so
            # the row would record a movement that never happened. Both columns
            # are non-null, so the negated Q has no three-valued-logic hole.
            models.CheckConstraint(
                condition=~models.Q(from_wallet=models.F('to_wallet')),
                name='transfer_wallets_differ',
            ),
        ]

    def __str__(self):
        return (
            f'{self.date} {self.from_wallet} -> {self.to_wallet} {self.amount}'
        )


class Budget(models.Model):
    """A monthly spending cap for one expense category."""

    category = models.ForeignKey(
        Category, on_delete=models.CASCADE, related_name='budgets',
    )
    # Always stored as the first day of the month it applies to.
    month = models.DateField(help_text='Any date in the target month.')
    amount = models.DecimalField(
        **MONEY_FIELD, validators=[MinValueValidator(Decimal('0.01'))],
    )

    class Meta:
        ordering = ['-month', 'category__name']
        constraints = [
            models.UniqueConstraint(
                'category', 'month', name='unique_budget_per_category_month',
            ),
            models.CheckConstraint(
                condition=models.Q(amount__gt=0), name='budget_amount_positive',
            ),
        ]

    def __str__(self):
        return f'{self.category} {self.month:%b %Y}: {self.amount}'

    def save(self, *args, **kwargs):
        # Normalise to the 1st so the unique constraint actually means
        # "one budget per category per month" whatever date was submitted.
        if self.month:
            self.month = self.month.replace(day=1)
        super().save(*args, **kwargs)


class ExchangeRate(models.Model):
    """The last known conversion rate for one currency pair.

    In the database rather than Django's cache for two reasons: it has to
    survive a restart (a cold cache plus no network would leave the app with no
    rate at all), and the settings strip both displays and edits it.

    ``rate`` carries six decimal places because one AUD is on the order of
    12,000 IDR -- rounding the rate to two places would move a large balance by
    thousands of rupiah.
    """

    base = models.CharField(max_length=3, default=BASE_CURRENCY)
    quote = models.CharField(max_length=3, default=QUOTE_CURRENCY)
    rate = models.DecimalField(
        max_digits=18, decimal_places=6,
        validators=[MinValueValidator(Decimal('0.000001'))],
        help_text='How many units of the quote currency one base unit buys.',
    )
    source = models.CharField(
        max_length=60, help_text='Provider host, or "manual" if typed in.',
    )
    fetched_at = models.DateTimeField(
        help_text='When this rate was obtained -- not when it was last checked.',
    )
    # Kept apart from `fetched_at` so a run of failed refreshes cannot make a
    # stale rate look fresh.
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint('base', 'quote', name='unique_currency_pair'),
        ]

    def __str__(self):
        return f'1 {self.base} = {self.rate} {self.quote}'

    @property
    def is_manual(self):
        return self.source == 'manual'

    @property
    def age(self):
        return timezone.now() - self.fetched_at

    @property
    def is_stale(self):
        # A manual rate is whatever the user decided it is, so it never goes
        # stale -- nagging about it would be nagging about their own choice.
        return not self.is_manual and self.age > RATE_STALE_AFTER

    @property
    def needs_refresh(self):
        return not self.is_manual and self.age > RATE_MAX_AGE
