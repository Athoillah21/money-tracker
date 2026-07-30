"""Fill the database with realistic sample data.

Purpose: a brand-new install shows empty charts, which makes it hard to tell
whether the app works or whether you have simply not entered anything. This
generates a few months of plausible rupiah transactions so every screen has
something to show.

    python manage.py seed_demo
    python manage.py seed_demo --months 12 --reset
"""

import random
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction as db_transaction
from django.utils import timezone

from tracker.analytics import add_months, month_end, month_start
from tracker.models import Budget, Category, Kind, Transaction, Wallet, WalletType

INCOME_CATEGORIES = [
    ('Salary', '1'),
    ('Freelance', '3'),
    ('Bonus', '6'),
    ('Investment', '7'),
]

EXPENSE_CATEGORIES = [
    ('Food & Drink', '2'),
    ('Transport', '4'),
    ('Rent', '8'),
    ('Utilities', '5'),
    ('Shopping', '7'),
    ('Health', '3'),
    ('Entertainment', '1'),
    ('Family', '6'),
]

WALLETS = [
    ('Cash', WalletType.CASH, '40'),
    ('BCA', WalletType.BANK, '950'),
    ('GoPay', WalletType.EWALLET, '20'),
]

# Ranges are in **cents**, so randrange stays integer arithmetic and no float
# ever touches an amount. Divided back to dollars at the point of use.
CENTS = Decimal('100')

# (category, min, max, roughly how many per month) -- cents
EXPENSE_PATTERN = [
    ('Food & Drink', 200, 950, 22),
    ('Transport', 80, 600, 14),
    ('Rent', 27_700, 27_700, 1),
    ('Utilities', 1_200, 5_100, 3),
    ('Shopping', 600, 7_100, 4),
    ('Health', 400, 4_000, 1),
    ('Entertainment', 240, 2_800, 3),
    ('Family', 1_600, 11_900, 2),
]

# Below this, the spend plausibly came out of a pocket rather than an account.
CASH_THRESHOLD_CENTS = 800

NOTES = {
    'Food & Drink': ['Lunch', 'Groceries', 'Coffee', 'Dinner out', 'Warung'],
    'Transport': ['Gojek', 'Fuel', 'Parking', 'Train', 'Grab'],
    'Rent': ['Monthly rent'],
    'Utilities': ['Electricity', 'Internet', 'Water', 'Phone credit'],
    'Shopping': ['Clothes', 'Household', 'Electronics', 'Books'],
    'Health': ['Pharmacy', 'Clinic', 'Vitamins'],
    'Entertainment': ['Cinema', 'Streaming', 'Concert', 'Games'],
    'Family': ['Gift', 'Support', 'Celebration'],
}

BUDGETS = {
    'Food & Drink': '198',
    'Transport': '63',
    'Shopping': '119',
    'Entertainment': '48',
}


class Command(BaseCommand):
    help = 'Create sample categories, wallets, budgets, and transactions.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--months', type=int, default=6,
            help='How many months of history to generate (default 6).',
        )
        parser.add_argument(
            '--reset', action='store_true',
            help='Delete existing transactions, budgets, categories and wallets first.',
        )
        parser.add_argument(
            '--seed', type=int, default=20260730,
            help='Random seed, so repeat runs produce the same data.',
        )

    @db_transaction.atomic
    def handle(self, *args, **options):
        months = max(1, options['months'])
        rng = random.Random(options['seed'])
        today = timezone.localdate()

        if options['reset']:
            # Order matters: transactions and budgets reference the rest.
            Transaction.objects.all().delete()
            Budget.objects.all().delete()
            Category.objects.all().delete()
            Wallet.objects.all().delete()
            self.stdout.write('Cleared existing data.')

        wallets = {}
        for name, wallet_type, opening in WALLETS:
            wallet, _ = Wallet.objects.get_or_create(
                name=name,
                defaults={
                    'wallet_type': wallet_type,
                    'opening_balance': Decimal(opening),
                },
            )
            wallets[name] = wallet

        categories = {}
        for name, slot in INCOME_CATEGORIES:
            categories[name], _ = Category.objects.get_or_create(
                name=name, kind=Kind.INCOME, defaults={'color_slot': slot},
            )
        for name, slot in EXPENSE_CATEGORIES:
            categories[name], _ = Category.objects.get_or_create(
                name=name, kind=Kind.EXPENSE, defaults={'color_slot': slot},
            )

        rows = []
        first_month = month_start(add_months(today, -(months - 1)))

        for offset in range(months):
            cursor = add_months(first_month, offset)
            last_day = min(month_end(cursor), today)

            # --- income: payroll on the 25th, plus occasional extras
            payday = min(cursor.replace(day=25), last_day)
            if payday >= cursor:
                rows.append(Transaction(
                    date=payday, category=categories['Salary'],
                    wallet=wallets['BCA'],
                    amount=Decimal(rng.randrange(67_500, 87_000, 2_500)) / CENTS,
                    note=f'Payroll {cursor:%B}',
                ))
            if rng.random() < 0.45:
                day = self._random_day(rng, cursor, last_day)
                rows.append(Transaction(
                    date=day, category=categories['Freelance'],
                    wallet=wallets['BCA'],
                    amount=Decimal(rng.randrange(8_000, 40_000, 1_000)) / CENTS,
                    note='Project payment',
                ))
            if cursor.month == 12 or rng.random() < 0.12:
                rows.append(Transaction(
                    date=self._random_day(rng, cursor, last_day),
                    category=categories['Bonus'], wallet=wallets['BCA'],
                    amount=Decimal(rng.randrange(16_000, 71_000, 5_000)) / CENTS,
                    note='Bonus',
                ))

            # --- expenses
            for cat_name, low, high, per_month in EXPENSE_PATTERN:
                # Scale the count for a partial current month, so this month
                # does not look artificially frugal next to the full ones.
                span = (last_day - cursor).days + 1
                days_in_month = (month_end(cursor) - cursor).days + 1
                count = max(1, round(per_month * span / days_in_month))

                if cat_name == 'Rent':
                    day = min(cursor.replace(day=1), last_day)
                    rows.append(Transaction(
                        date=day, category=categories[cat_name],
                        wallet=wallets['BCA'], amount=Decimal(low) / CENTS,
                        note='Monthly rent',
                    ))
                    continue

                for _ in range(count):
                    cents = rng.randrange(low, high + 1, 5)
                    wallet = wallets[
                        'Cash' if cents < CASH_THRESHOLD_CENTS
                        else rng.choice(['BCA', 'GoPay', 'Cash'])
                    ]
                    rows.append(Transaction(
                        date=self._random_day(rng, cursor, last_day),
                        category=categories[cat_name],
                        wallet=wallet,
                        amount=Decimal(cents) / CENTS,
                        note=rng.choice(NOTES[cat_name]),
                    ))

        Transaction.objects.bulk_create(rows, batch_size=500)

        # Budgets for the current month, so the meters have something to show.
        this_month = month_start(today)
        created_budgets = 0
        for cat_name, amount in BUDGETS.items():
            _, created = Budget.objects.get_or_create(
                category=categories[cat_name], month=this_month,
                defaults={'amount': Decimal(amount)},
            )
            created_budgets += int(created)

        self.stdout.write(self.style.SUCCESS(
            f'Created {len(rows)} transactions across {months} month(s), '
            f'{len(categories)} categories, {len(wallets)} wallets, '
            f'and {created_budgets} budget(s).'
        ))
        self.stdout.write(
            'Now create a login if you have not already:\n'
            '  python manage.py createsuperuser'
        )

    @staticmethod
    def _random_day(rng, first, last):
        span = (last - first).days
        return first + timedelta(days=rng.randint(0, max(span, 0)))
